"""数据位置：会话记录（Claude Code、Codex 和 Gemini）、桌面应用的会话清单（含 multi-claude 的各个配置）、本工具自己的索引。"""
import base64
import contextlib
import glob
import json
import os
import re
import sqlite3
import threading

from . import codex as codex_mod, gemini as gemini_mod
from .util import file_stamp as _file_stamp, readonly_sqlite

# 清单里只留用得到的字段：完整的记录带着几十 KB 的提示词快照，缓存起来没有意义
KEEP = ('sessionId', 'cliSessionId', 'priorCliSessionIds', 'title', 'cwd', 'createdAt', 'lastActivityAt', 'isArchived',
        'forkedFromSessionId', 'model', 'effort', 'permissionMode', 'completedTurns', 'writtenBranches', 'postTurnSummary')
EMAIL_EXACT = re.compile(r'^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$')
GEMINI_CLI_EMAIL = re.compile(r'(?:applyAuthResult:\s*email=|authenticated successfully as\s+)([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})')


def _scandir(path):
    try:
        return os.scandir(path)
    except OSError:
        return None


def _iter_dirs(path):
    """安全列出某目录下的直接子目录 DirEntry，目录不存在或无权限时静默跳过。"""
    it = _scandir(path)
    if it is None:
        return
    with it:
        for e in it:
            try:
                if e.is_dir(follow_symlinks=False):
                    yield e
            except OSError:
                continue


def _walk_matching(root, pred):
    """用 os.scandir 递归遍历文件，复用 DirEntry.stat()（Windows 上零额外 stat 系统调用）。"""
    stack = [root]
    while stack:
        d = stack.pop()
        it = _scandir(d)
        if it is None:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False) and pred(e.name):
                        st = e.stat(follow_symlinks=False)
                        yield e.path, st.st_size, st.st_mtime_ns
                except OSError:
                    continue


def gemini_app_dirs():
    """Antigravity 桌面应用本地配置目录（用于读取登录邮箱元数据 app_storage.json）。"""
    home = os.path.expanduser('~')
    seen, dirs = set(), []
    for base in (os.environ.get('APPDATA'), os.path.join(home, 'Library', 'Application Support'), os.path.join(home, '.config')):
        if not base:
            continue
        d = os.path.join(base, 'Antigravity')
        if os.path.isfile(os.path.join(d, 'app_storage.json')):
            key = os.path.normcase(os.path.realpath(d))
            if key not in seen:
                seen.add(key)
                dirs.append(d)
    return dirs


def app_dirs():
    """桌面应用的数据目录 → [(目录, 配置名)]。配置名是 multi-claude 的配置，普通安装的应用为空。

    - 普通安装在 %APPDATA%\\Claude；2.42304 起搬到 %LOCALAPPDATA%\\Claude-Data\\<包名>
    - 商店版把 AppData 重定向到 Packages 下
    - multi-claude 每个配置一份数据目录：~/.multi-claude/data/Claude-<配置名>；0.1.3 以前放在 %LOCALAPPDATA%\\Claude-<配置名>
    - macOS、Linux 各一处
    """
    home = os.path.expanduser('~')
    out = []
    for base in (os.environ.get('APPDATA'), os.path.join(home, 'Library', 'Application Support'), os.path.join(home, '.config')):
        if base:
            out.append((os.path.join(base, 'Claude'), ''))
    local = os.environ.get('LOCALAPPDATA')
    if local:
        out += [(d, '') for d in glob.glob(os.path.join(local, 'Claude-Data', '*'))]
        out += [(d, '') for d in glob.glob(os.path.join(local, 'Packages', 'Claude_*', 'LocalCache', 'Roaming', 'Claude'))]
        for d in (glob.glob(os.path.join(local, 'Claude-*'))
                  + glob.glob(os.path.join(local, 'Packages', 'Claude_*', 'LocalCache', 'Local', 'Claude-*'))):
            name = os.path.basename(d)[7:]
            if name != 'Data':                  # Claude-Data 是上面那层，Claude-3p 是应用自己的
                out.append((d, '' if name == '3p' else name))
    out += [(d, os.path.basename(d)[7:]) for d in glob.glob(os.path.join(home, '.multi-claude', 'data', 'Claude-*'))]
    seen, dirs = set(), []
    for d, name in out:
        key = os.path.normcase(os.path.realpath(d))
        if key not in seen and os.path.isdir(os.path.join(d, 'claude-code-sessions')):
            seen.add(key)
            dirs.append((d, name))
    return dirs


def jwt_claims(token):
    """只解开身份令牌中间那段声明（不验证签名，也不碰别的令牌），用来认出登录的是哪个邮箱。"""
    try:
        seg = token.split('.')[1]
        return json.loads(base64.urlsafe_b64decode(seg + '=' * (-len(seg) % 4)))
    except (AttributeError, IndexError, ValueError):
        return {}


def read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class _FileCache:
    """按单个文件的 (mtime_ns, size) 缓存解析结果，并自动清理已删除的文件条目。"""

    def __init__(self):
        self._items = {}

    def get(self, path, loader, stamp=None):
        if stamp is None:
            stamp = _file_stamp(path)
        if stamp is None:
            return None
        hit = self._items.get(path)
        if hit and hit[0] == stamp:
            return hit[1]
        val = loader(path)
        self._items[path] = (stamp, val)
        return val

    def prune(self, keep):
        if len(self._items) > len(keep):
            for p in [p for p in self._items if p not in keep]:
                del self._items[p]


class _StampCache:
    """按一组文件的状态指纹缓存聚合结果：任何文件没变动时直接返回上次值（保持对象引用不变）。"""

    def __init__(self, initial):
        self._stamp = None
        self._value = initial

    def load(self, paths, builder):
        stamp = tuple((p, _file_stamp(p)) for p in paths if p)
        if self._stamp == stamp:
            return self._value
        self._value = builder()
        self._stamp = stamp
        return self._value

    def load_stamped(self, stamp, builder):
        if self._stamp == stamp:
            return self._value
        self._value = builder()
        self._stamp = stamp
        return self._value


class Sources:
    def __init__(self, root=None, stores=None, home=None, codex=None, profile=None, jobs=None, gemini=None):
        user = os.path.expanduser('~')
        config = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.join(user, '.claude')
        self.root = os.path.abspath(root or os.path.join(config, 'projects'))
        self.jobs = os.path.abspath(jobs or os.path.join(os.path.dirname(self.root), 'jobs'))
        # stores：[(会话清单目录, 配置名)]；也接受只给目录
        if stores is None:
            self.apps = app_dirs()
            self.stores = [(os.path.join(d, 'claude-code-sessions'), name) for d, name in self.apps]
        else:
            self.stores = [s if isinstance(s, tuple) else (s, '') for s in stores]
            self.apps = [(os.path.dirname(d), name) for d, name in self.stores]
        self.codex = os.path.abspath(codex or os.environ.get('CODEX_HOME') or os.path.join(user, '.codex'))
        self.gemini = os.path.abspath(gemini or os.environ.get('GEMINI_HOME') or os.path.join(user, '.gemini'))
        self.gemini_app = gemini_app_dirs() if gemini is None else [self.gemini]
        # Claude Code 自己登录的账号记在这里（设了 CLAUDE_CONFIG_DIR 时在那个目录里）
        self.profile = profile or os.path.join(os.environ.get('CLAUDE_CONFIG_DIR') or user, '.claude.json')
        self.home = os.path.abspath(home or os.environ.get('SESSIONTOOL_HOME') or os.path.join(user, '.sessiontool'))
        self._manifests = _FileCache()
        self._manifests_agg = _StampCache({})
        self._sidecars = _FileCache()
        self._sidecars_agg = _StampCache(({}, {}, {}))
        self._threads = _StampCache({})
        self._gemini = _StampCache({})
        self._gemini_projects = _StampCache({})
        self._gemini_swarms = _StampCache({})
        self._swarm_files = _FileCache()
        self._hints = _StampCache(({}, {}))
        self._plan_usage = _StampCache([])
        self._cycle = threading.local()

    @contextlib.contextmanager
    def scan_cycle(self):
        """单次刷新周期内合并对 ~/.claude/projects 的遍历：transcripts 与 sidecars 共享同一次目录扫描。"""
        depth = getattr(self._cycle, 'depth', 0)
        self._cycle.depth = depth + 1
        try:
            yield
        finally:
            depth = getattr(self._cycle, 'depth', 1) - 1
            self._cycle.depth = depth
            if depth <= 0:
                self._cycle.claude = None

    def _scan_claude_root(self):
        """单遍扫描 Claude projects 目录，同时收集记录文件、custom-title.json 与 subagents/*.meta.json。"""
        in_cycle = getattr(self._cycle, 'depth', 0) > 0
        if in_cycle:
            cached = getattr(self._cycle, 'claude', None)
            if cached is not None:
                return cached
        transcripts, title_files, agent_meta_files = [], [], []
        for proj in _iter_dirs(self.root):
            pit = _scandir(proj.path)
            if pit is None:
                continue
            with pit:
                for e in pit:
                    try:
                        if e.is_file(follow_symlinks=False):
                            if e.name.endswith('.jsonl'):
                                st = e.stat(follow_symlinks=False)
                                transcripts.append((e.path, 'claude', st.st_size, st.st_mtime_ns))
                        elif e.is_dir(follow_symlinks=False):
                            tp = os.path.join(e.path, 'custom-title.json')
                            stamp = _file_stamp(tp)
                            if stamp is not None:
                                title_files.append((tp, stamp, e.name))
                            sit = _scandir(os.path.join(e.path, 'subagents'))
                            if sit is not None:
                                with sit:
                                    for se in sit:
                                        if not se.is_file(follow_symlinks=False):
                                            continue
                                        if se.name.endswith('.jsonl'):
                                            st = se.stat(follow_symlinks=False)
                                            transcripts.append((se.path, 'claude', st.st_size, st.st_mtime_ns))
                                        elif se.name.endswith('.meta.json'):
                                            st = se.stat(follow_symlinks=False)
                                            aid = re.sub(r'^agent-', '', se.name[:-10])
                                            agent_meta_files.append((se.path, (st.st_mtime_ns, st.st_size), aid))
                    except OSError:
                        continue
        res = (transcripts, title_files, agent_meta_files)
        if in_cycle:
            self._cycle.claude = res
        return res

    def gemini_dirs(self):
        """Gemini（Antigravity 应用与 CLI）的数据目录 → [(目录, 来源)]。
        支持直接指向 ~/.gemini（自动找下面的 antigravity 和 antigravity-cli），也支持直接指向其中某一个目录。"""
        cands = [
            (os.path.join(self.gemini, 'antigravity-cli'), 'antigravity-cli'),
            (os.path.join(self.gemini, 'antigravity'), 'antigravity'),
            (self.gemini, 'antigravity-cli' if os.path.basename(self.gemini).lower().endswith('-cli') else 'antigravity'),
        ]
        seen, dirs = set(), []
        for d, origin in cands:
            if not (os.path.isdir(os.path.join(d, 'brain')) or os.path.isfile(os.path.join(d, 'conversation_summaries.db'))):
                continue
            key = os.path.normcase(os.path.realpath(d))
            if key not in seen:
                seen.add(key)
                dirs.append((d, origin))
        return dirs

    def transcripts_with_stat(self):
        """[(路径, 来源, size, mtime_ns)]：用 os.scandir 一次性收集各来源记录与文件状态，避免重复 stat。"""
        claude_rows, _, _ = self._scan_claude_root()
        out = list(claude_rows)
        # Codex：sessions/**/rollout-*.jsonl 与 archived_sessions/**/rollout-*.jsonl
        is_rollout = lambda n: n.startswith('rollout-') and n.endswith('.jsonl')
        for sub in ('sessions', 'archived_sessions'):
            for p, sz, mt in _walk_matching(os.path.join(self.codex, sub), is_rollout):
                out.append((p, 'codex', sz, mt))
        # Gemini（Antigravity）：<dir>/brain/*/.system_generated/logs/transcript_full.jsonl（回退 transcript.jsonl）
        for d, _ in self.gemini_dirs():
            for conv in _iter_dirs(os.path.join(d, 'brain')):
                logs = os.path.join(conv.path, '.system_generated', 'logs')
                full = os.path.join(logs, 'transcript_full.jsonl')
                stamp = _file_stamp(full)
                if stamp is not None:
                    out.append((full, 'gemini', stamp[1], stamp[0]))
                else:
                    compact = os.path.join(logs, 'transcript.jsonl')
                    stamp = _file_stamp(compact)
                    if stamp is not None:
                        out.append((compact, 'gemini', stamp[1], stamp[0]))
        out.sort(key=lambda x: x[0])
        return out

    def transcripts(self):
        """[(路径, 来源)]：Claude Code、Codex 和 Gemini（Antigravity）的会话记录。"""
        return [(p, src) for p, src, _, _ in self.transcripts_with_stat()]

    def app_sessions(self):
        """应用的会话清单：{sessionId: 记录}。记录里补上 _account、_org（清单所在的子目录，也就是登录的账号和组织）
        和 _store（multi-claude 的配置名）。一个会话在多处出现时（multi-claude 的配置常从普通应用复制而来）取最近活动的那份。"""
        entries = []
        is_manifest = lambda n: n.startswith('local_') and n.endswith('.json')
        for d, name in self.stores:
            for p, sz, mt in _walk_matching(d, is_manifest):
                entries.append((p, (mt, sz), d, name))
        entries.sort(key=lambda x: x[0])
        stamp = tuple((p, st, name) for p, st, _, name in entries)

        def build():
            out, seen = {}, set()
            for p, st, base, store_name in entries:
                seen.add(p)

                def parse_manifest(path, b=base, sn=store_name):
                    r = read_json(path)
                    if not isinstance(r, dict) or not r.get('sessionId') or not r.get('cliSessionId'):
                        return None
                    rel = os.path.relpath(os.path.dirname(path), b).split(os.sep)
                    rel = (rel + ['', ''])[:2] if rel != ['.'] else ['', '']
                    return dict({k: r[k] for k in KEEP if k in r}, _account=rel[0], _org=rel[1], _store=sn)

                r = self._manifests.get(p, parse_manifest, st)
                if not r:
                    continue
                old = out.get(r['sessionId'])
                if not old or (r.get('lastActivityAt') or 0) >= (old.get('lastActivityAt') or 0):
                    out[r['sessionId']] = r
            self._manifests.prune(seen)
            return out

        return self._manifests_agg.load_stamped(stamp, build)

    def claude_sidecars(self):
        """Claude Code CLI 的旁路状态：(后台任务 {sessionId: {name, state}}, 自定义标题 {sessionId: title}, 子代理元信息 {agentId: dict})。
        在 claude agents 里按 Ctrl+X（或 claude rm）删除后台会话时，jobs/<jobId>/state.json 会被删掉，但 .jsonl 原样保留。"""
        job_files = []
        for e in _iter_dirs(self.jobs):
            sp = os.path.join(e.path, 'state.json')
            stamp = _file_stamp(sp)
            if stamp is not None:
                job_files.append((sp, stamp))
        _, title_files, agent_meta_files = self._scan_claude_root()
        title_files = list(title_files)
        agent_meta_files = list(agent_meta_files)
        job_files.sort()
        title_files.sort()
        agent_meta_files.sort()
        stamp = (tuple(job_files), tuple((p, st) for p, st, _ in title_files),
                 tuple((p, st) for p, st, _ in agent_meta_files))

        def build():
            jobs, titles, agent_metas, seen = {}, {}, {}, set()
            for p, st in job_files:
                seen.add(p)
                r = self._sidecars.get(p, read_json, st)
                if isinstance(r, dict) and isinstance(r.get('sessionId'), str) and r['sessionId']:
                    jobs[r['sessionId']] = {'name': str(r.get('name') or '').strip(), 'state': str(r.get('state') or '')}
            for p, st, sid in title_files:
                seen.add(p)
                r = self._sidecars.get(p, read_json, st)
                if isinstance(r, dict) and 'customTitle' in r:
                    titles[sid] = str(r.get('customTitle') or '').strip()
            for p, st, aid in agent_meta_files:
                seen.add(p)
                r = self._sidecars.get(p, read_json, st)
                if isinstance(r, dict):
                    agent_metas[aid] = {
                        'description': str(r.get('description') or '').strip(),
                        'agentType': str(r.get('agentType') or '').strip(),
                        'model': str(r.get('model') or '').strip(),
                        'finished': bool(r.get('finished')),
                    }
            self._sidecars.prune(seen)
            return jobs, titles, agent_metas

        return self._sidecars_agg.load_stamped(stamp, build)

    def account_hints(self):
        """能确定的账号 → 邮箱：Claude Code 终端登录账号、Codex 登录账号、Antigravity 登录账号。
        另外给出 multi-claude 各配置最近登录的账号 → 配置名，没有邮箱时拿它当名字。文件没改过就用上次的结果。"""
        codex_auth = os.path.join(self.codex, 'auth.json')
        gem_storages = [os.path.join(d, 'app_storage.json') for d in self.gemini_app]
        gem_cli_log = os.path.join(self.gemini, 'antigravity-cli', 'cli.log')
        gem_rot_logs = sorted(glob.glob(os.path.join(self.gemini, 'antigravity-cli', 'log', 'cli-*.log')), reverse=True)[:1]
        paths = ([self.profile, codex_auth, gem_cli_log] + gem_rot_logs + gem_storages
                 + [os.path.join(p, 'config.json') for p, n in self.apps if n])

        def build():
            emails, names = {}, {}
            d = read_json(self.profile)
            oa = d.get('oauthAccount') if isinstance(d, dict) else None
            if isinstance(oa, dict) and oa.get('accountUuid') and oa.get('emailAddress'):
                emails[oa['accountUuid']] = oa['emailAddress']
            d = read_json(codex_auth)
            token = ((d or {}).get('tokens') or {}).get('id_token') if isinstance(d, dict) else None
            claims = jwt_claims(token) if token else {}
            acct = (claims.get('https://api.openai.com/auth') or {}).get('chatgpt_account_id')
            if acct and claims.get('email'):
                emails[acct] = claims['email']
            gem_email = ''
            for sp in gem_storages:
                gd = read_json(sp)
                u = (gd.get('agy.onboarding.lastLoginUsername') or '').strip() if isinstance(gd, dict) else ''
                if EMAIL_EXACT.fullmatch(u):
                    gem_email = u
                    break
            if not gem_email:
                log_cands = [gem_cli_log] + sorted(glob.glob(os.path.join(self.gemini, 'antigravity-cli', 'log', 'cli-*.log')), reverse=True)
                for lp in log_cands:
                    try:
                        with open(lp, encoding='utf-8', errors='ignore') as f:
                            found = GEMINI_CLI_EMAIL.findall(f.read(200000))
                        if found:
                            gem_email = found[-1]
                            break
                    except OSError:
                        pass
            if gem_email:
                emails['gemini:' + gem_email.lower()] = gem_email
            for path, name in self.apps:
                d = read_json(os.path.join(path, 'config.json')) if name else None
                if isinstance(d, dict) and d.get('lastKnownAccountUuid'):
                    names[d['lastKnownAccountUuid']] = name
            return emails, names

        return self._hints.load(paths, build)

    def codex_threads(self):
        """Codex 的线程表 {线程 ID: 行}（标题、是否归档、模型、子代理父子关系……），在 state_<版本>.sqlite 里。
        老版本只有 session_index.jsonl，那里只有改过的名字。数据库改过才重读；读不了就当没有。"""
        dbs = []
        it = _scandir(self.codex)
        if it is not None:
            with it:
                for e in it:
                    m = re.fullmatch(r'state_(\d+)\.sqlite', e.name)
                    if m:
                        dbs.append((int(m.group(1)), e.path))
        dbs.sort()
        db_path = dbs[-1][1] if dbs else ''
        names = os.path.join(self.codex, 'session_index.jsonl')
        watch = ([db_path, db_path + '-wal'] if db_path else []) + [names]

        def build():
            out = {}
            try:
                with open(names, encoding='utf-8') as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(r, dict) and r.get('id') and r.get('thread_name'):
                            out.setdefault(r['id'], {})['name'] = r['thread_name']
            except OSError:
                pass
            if db_path:
                try:
                    with readonly_sqlite(db_path) as con:
                        con.row_factory = sqlite3.Row
                        proj_names = {}
                        try:
                            for pr in con.execute('SELECT id, name FROM projects'):
                                if pr['id'] and pr['name']:
                                    proj_names[pr['id']] = str(pr['name']).strip()
                        except sqlite3.Error:
                            pass
                        for r in con.execute('SELECT * FROM threads'):
                            r = dict(r)
                            tid = r.get('id')
                            if not tid:
                                continue
                            cur = out.setdefault(tid, {})
                            cur.update({k: v for k, v in r.items() if v is not None and (v != '' or k not in cur)})
                            pid = r.get('project_id')
                            if pid and pid in proj_names:
                                cur['_project_name'] = proj_names[pid]
                            # 兼容新版 threads.source 里的 JSON 子代理元信息与 attached_thread_parent_id
                            src_raw = r.get('source')
                            if isinstance(src_raw, str) and src_raw.startswith('{'):
                                try:
                                    sd = json.loads(src_raw)
                                except ValueError:
                                    sd = None
                                ts = ((sd or {}).get('subagent') or {}).get('thread_spawn') if isinstance(sd, dict) else None
                                if isinstance(ts, dict):
                                    if ts.get('parent_thread_id'):
                                        cur.setdefault('_parent', ts['parent_thread_id'])
                                    if isinstance(ts.get('agent_path'), str) and ts['agent_path'].strip():
                                        cur.setdefault('_agent_path', ts['agent_path'].strip())
                                    if isinstance(ts.get('agent_nickname'), str) and ts['agent_nickname'].strip():
                                        cur.setdefault('_agent_nick', ts['agent_nickname'].strip())
                                    if isinstance(ts.get('agent_role'), str) and ts['agent_role'].strip():
                                        cur.setdefault('_agent_role', ts['agent_role'].strip())
                                    lbl = codex_mod.agent_label(ts.get('agent_path'), ts.get('agent_nickname'), ts.get('agent_role'))
                                    if lbl:
                                        cur.setdefault('_agent_name', lbl)
                            if r.get('attached_thread_parent_id'):
                                cur.setdefault('_parent', r['attached_thread_parent_id'])
                            if isinstance(r.get('agent_path'), str) and r['agent_path'].strip():
                                cur.setdefault('_agent_path', r['agent_path'].strip())
                            if isinstance(r.get('agent_nickname'), str) and r['agent_nickname'].strip():
                                cur.setdefault('_agent_nick', r['agent_nickname'].strip())
                            if isinstance(r.get('agent_role'), str) and r['agent_role'].strip():
                                cur.setdefault('_agent_role', r['agent_role'].strip())
                            lbl_top = codex_mod.agent_label(
                                cur.get('_agent_path') or r.get('agent_path'),
                                cur.get('_agent_nick') or r.get('agent_nickname'),
                                cur.get('_agent_role') or r.get('agent_role'),
                            )
                            if lbl_top:
                                cur['_agent_name'] = lbl_top
                        try:
                            for parent_id, child_id in con.execute('SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges'):
                                if parent_id and child_id:
                                    out.setdefault(child_id, {}).setdefault('_parent', parent_id)
                        except sqlite3.Error:
                            pass
                except sqlite3.Error:
                    pass
            return out

        return self._threads.load(watch, build)

    def gemini_summaries(self):
        """Gemini（Antigravity）的会话元数据 {会话 ID: 行}（标题、工作区、父会话、是否归档……），
        来自各数据目录的 conversation_summaries.db（只读打开）。数据库改过才重读。"""
        dbs = [os.path.join(d, 'conversation_summaries.db') for d, _ in self.gemini_dirs()]
        dbs = [db for db in dbs if os.path.isfile(db)]
        watch = [p for db in dbs for p in (db, db + '-wal')]
        cols = ('conversation_id', 'title', 'preview', 'workspace_uris', 'project_id', 'status', 'source',
                'agent_name', 'parent_conversation_id', 'nesting_depth', 'killed', 'last_modified_time', 'group_id', 'raw_summary')

        def build():
            out = {}
            for db in dbs:
                try:
                    with readonly_sqlite(db) as con:
                        con.row_factory = sqlite3.Row
                        have = {r[1] for r in con.execute('PRAGMA table_info(conversation_summaries)')}
                        pick = [c for c in cols if c in have]
                        if 'conversation_id' in pick:
                            for r in con.execute('SELECT %s FROM conversation_summaries' % ','.join(pick)):
                                r = dict(r)
                                cid = r.get('conversation_id')
                                if not cid:
                                    continue
                                rs = r.pop('raw_summary', None)
                                cur = out.setdefault(cid, {})
                                cur.update({k: v for k, v in r.items() if v is not None and (v != '' or k not in cur)})
                                if isinstance(rs, (bytes, bytearray)):
                                    p_id, r_id, a_name = gemini_mod.decode_summary_parent(rs, cid)
                                    if p_id and not cur.get('parent_conversation_id'):
                                        cur['parent_conversation_id'] = p_id
                                    if r_id and r_id.lower() != cid.lower():
                                        cur.setdefault('root_conversation_id', r_id)
                                    if a_name and not cur.get('agent_name'):
                                        cur['agent_name'] = a_name
                        try:
                            for cid, pid in con.execute('SELECT conversation_id, parent_id FROM conversation_parents'):
                                if cid and pid:
                                    out.setdefault(cid, {}).setdefault('parent_conversation_id', pid)
                        except sqlite3.Error:
                            pass
                        try:
                            for cid, arch in con.execute('SELECT conversation_id, MAX(archived) FROM conversations_fts GROUP BY conversation_id'):
                                if cid and arch:
                                    out.setdefault(cid, {})['archived'] = 1
                        except sqlite3.Error:
                            pass
                except sqlite3.Error:
                    pass
            return out

        return self._gemini.load(watch, build)

    def gemini_projects(self):
        """Antigravity 项目配置 {project_id: {'name': 名称, 'cwd': 路径}}，位于 ~/.gemini/config/projects/*.json。"""
        files = []
        pdir = os.path.join(self.gemini, 'config', 'projects')
        it = _scandir(pdir)
        if it is not None:
            with it:
                for e in it:
                    if e.name.endswith('.json') and e.is_file(follow_symlinks=False):
                        files.append(e.path)
        files.sort()

        def build():
            out = {}
            for p in files:
                d = read_json(p)
                if not isinstance(d, dict) or not isinstance(d.get('id'), str) or not d['id']:
                    continue
                name = str(d.get('name') or '').strip()
                cwd = ''
                pr = d.get('projectResources')
                res = pr.get('resources') if isinstance(pr, dict) else pr if isinstance(pr, list) else None
                for item in res or ():
                    u = (item.get('uri') or item.get('path') or item.get('workspaceUri') or '') if isinstance(item, dict) else item if isinstance(item, str) else ''
                    if isinstance(u, str) and u.strip():
                        cwd = u.strip()
                        break
                out[d['id']] = {'name': name, 'cwd': cwd}
            return out

        return self._gemini_projects.load(files, build)

    def gemini_swarms(self):
        """Antigravity 原生 Swarm 协作元数据 {root_cid: dict}，来自 <brain>/<cid>/.system_generated/swarm/{swarm,members,plan}.json 与 board.jsonl。"""
        entries = []
        for d, _ in self.gemini_dirs():
            for conv in _iter_dirs(os.path.join(d, 'brain')):
                sdir = os.path.join(conv.path, '.system_generated', 'swarm')
                stamps = []
                for fn in ('swarm.json', 'members.json', 'plan.json', 'board.jsonl'):
                    fp = os.path.join(sdir, fn)
                    st = _file_stamp(fp)
                    if st is not None:
                        stamps.append((fn, fp, st))
                if stamps:
                    entries.append((conv.name, tuple(stamps)))
        entries.sort(key=lambda x: x[0])
        stamp = tuple(entries)

        def _read_board(path):
            rows = []
            try:
                with open(path, encoding='utf-8') as f:
                    for idx, line in enumerate(f, 1):
                        if not line.strip():
                            continue
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(r, dict):
                            seq = r.get('seq')
                            rows.append({
                                'seq': seq if isinstance(seq, int) and not isinstance(seq, bool) else idx,
                                'agent': str(r.get('agent') or '').strip(),
                                'kind': str(r.get('kind') or '').strip(),
                                'time': str(r.get('time') or '').strip(),
                                'text': str(r.get('text') or '').strip(),
                            })
            except OSError:
                pass
            return rows

        def build():
            out, seen = {}, set()
            for cid, stamps in entries:
                by_fn = {}
                for fn, fp, st in stamps:
                    seen.add(fp)
                    loader = _read_board if fn == 'board.jsonl' else read_json
                    by_fn[fn] = self._swarm_files.get(fp, loader, st)
                sw_raw = by_fn.get('swarm.json') if isinstance(by_fn.get('swarm.json'), dict) else {}
                mem_raw = by_fn.get('members.json') if isinstance(by_fn.get('members.json'), dict) else {}
                plan_raw = by_fn.get('plan.json') if isinstance(by_fn.get('plan.json'), dict) else {}
                board = by_fn.get('board.jsonl') if isinstance(by_fn.get('board.jsonl'), list) else []
                members = {}
                m_dict = mem_raw.get('members') if isinstance(mem_raw.get('members'), dict) else {}
                for mname, minfo in m_dict.items():
                    if not isinstance(minfo, dict) or not mname:
                        continue
                    mcid = str(minfo.get('conversation_id') or '').strip()
                    raw_model = str(minfo.get('applied_model') or minfo.get('desired_model') or minfo.get('model') or '').strip()
                    pm, pe = gemini_mod.parse_model(raw_model)
                    killed = (bool(minfo.get('killed'))
                              or str(minfo.get('phase') or '').upper() == 'KILLED'
                              or str(minfo.get('desired_state') or '').upper() == 'KILLED')
                    wake = str(minfo.get('wake_mode') or '').lower()
                    phase = str(minfo.get('phase') or '').upper()
                    state = 'killed' if killed else ('waiting' if wake in ('mentions', 'all') else ('running' if phase == 'RUNNING' else ''))
                    members[str(mname).strip()] = {
                        'cid': mcid,
                        'model': pm,
                        'effort': pe,
                        'state': state,
                        'role': str(minfo.get('role') or '').strip(),
                        'workspace': str(minfo.get('workspace_mode') or '').strip(),
                    }
                if not members and not board and not sw_raw:
                    continue
                goal_raw = plan_raw.get('goal') if isinstance(plan_raw.get('goal'), dict) else {}
                goal = {'title': str(goal_raw.get('title') or '').strip(),
                        'line': str(goal_raw.get('line') or '').strip()} if (goal_raw.get('title') or goal_raw.get('line')) else None
                threads = []
                for th in (plan_raw.get('threads') or ()) if isinstance(plan_raw.get('threads'), list) else ():
                    if isinstance(th, dict):
                        threads.append({
                            'id': str(th.get('id') or '').strip(),
                            'title': str(th.get('title') or '').strip(),
                            'goal': str(th.get('goal') or '').strip(),
                            'tasks': [str(x).strip() for x in (th.get('tasks') or ()) if isinstance(x, str) and x.strip()],
                        })
                tasks_raw = plan_raw.get('tasks') if isinstance(plan_raw.get('tasks'), dict) else {}
                tasks = {str(k).strip(): str(v).strip() for k, v in tasks_raw.items() if k and isinstance(v, str) and v.strip()}
                out[cid] = {
                    'swarm_id': str(sw_raw.get('swarm_id') or cid).strip(),
                    'created_at': str(sw_raw.get('created_at') or '').strip(),
                    'title': str(mem_raw.get('title') or (goal or {}).get('title') or '').strip(),
                    'members': members,
                    'goal': goal,
                    'threads': threads,
                    'tasks': tasks,
                    'board': board,
                    'board_n': len(board),
                }
            self._swarm_files.prune(seen)
            return out

        return self._gemini_swarms.load_stamped(stamp, build)

    def plan_usage(self):
        """应用隔一会儿记一次各组织的额度用量：[(组织 ID, 毫秒时间, 5 小时窗口 %, 7 天窗口 %)]，按时间排好。"""
        paths = [os.path.join(path, 'plan-usage-history.json') for path, _ in self.apps]

        def build():
            out = set()
            for p in paths:
                d = read_json(p)
                for s in d.get('samples') or [] if isinstance(d, dict) else []:
                    u = s.get('u') if isinstance(s, dict) else None
                    if isinstance(u, dict) and s.get('org') and isinstance(s.get('t'), (int, float)):
                        fh, sd = u.get('fh'), u.get('sd')
                        if fh is not None or sd is not None:
                            out.add((s['org'], int(s['t']), fh, sd))
            return sorted(out, key=lambda x: x[1])

        return self._plan_usage.load(paths, build)
