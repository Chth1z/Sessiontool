"""应用会话 ↔ 记录文件：合并、去重、识别复刻与改写分支，整理成可渲染的条目；会话属于哪个账号、用了多少。

磁盘上的实际情况：
- 一个应用会话可能对应多份 .jsonl（压缩或重启后新建），新文件会带着旧消息的副本（uuid 不变）。
- 复刻出的会话，记录从父会话最近一次压缩处开始；更早的历史只在父会话的文件里。
- 回复进行中追加的消息记在 attachment 行里，不是 user 行。
- 应用的会话清单按 <账号>/<组织>/ 分目录存放；multi-claude 的每个配置各有一份清单。
- Codex 一个线程一份记录，标题、归档这些在它自己的线程表里。
- Gemini（Antigravity）一个会话一份记录，标题、工作区、归档与子代理归属在 conversation_summaries.db 里。
"""
import collections
import dataclasses
import json
import os
import re
import threading
import time
import zlib

from . import claude as claude_mod, codex as codex_mod, gemini as gemini_mod, pricing, providers
from .util import is_opaque_cipher, load_json_dict, parse_iso_local as local_time, trim_peer_text

SUMMARY_KEYS = ('first', 'last', 'n_user', 'n_asst', 'n_tools', 'n_shots', 'n_images', 'n_sent',
                'n_compact', 'n_branch', 'nfiles', 'first_prompt', 'last_prompt', 'usage', 'day_counts')
CACHE_LIMIT = 96
MENTION_RE = re.compile(r'(?<![A-Za-z0-9._%+-])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})')
TASK_ID_RE = re.compile(r'#(\d+)\b')


class _LRU(collections.OrderedDict):
    """容量受控的轻量 LRU 缓存，避免长时间打开大量超大本地会话导致内存只增不减。"""

    def __init__(self, limit=CACHE_LIMIT):
        super().__init__()
        self._limit = limit

    def get_lru(self, key):
        val = self.get(key)
        if val is not None:
            self.move_to_end(key)
        return val

    def put_lru(self, key, val):
        self[key] = val
        self.move_to_end(key)
        while len(self) > self._limit:
            self.popitem(last=False)

AUTO_CONTINUE = 'I hit my usage limit while you were working'
INTERRUPT = re.compile(r'\[Request interrupted by user[^\]]*\]')
META_CMD_RE = re.compile(r'[\w:.-]+')
NOTE_PREFIX = ('<task-notification', '<ci-monitor-event')
EDIT_TOOLS = providers.EDIT_TOOLS
DESKTOP_ENTRYPOINTS = ('claude-desktop', 'claude-desktop-3p', 'local-agent', 'local_agent')
clean_prompt = claude_mod.clean_prompt
# 内置斜杠命令（/model、/compact 等）：哪怕后面带参数也不算真正的首问标题；用户自定义技能带参数时则保留
BUILTIN_CMDS = frozenset((
    'model', 'compact', 'clear', 'fast', 'effort', 'status', 'cost', 'usage', 'context', 'config', 'settings',
    'permissions', 'allowed-tools', 'memory', 'doctor', 'help', 'init', 'login', 'logout', 'rename', 'tag', 'color',
    'theme', 'vim', 'ide', 'mcp', 'hooks', 'plugin', 'plugins', 'reload-plugins', 'agents', 'resume', 'continue',
    'fork', 'rewind', 'branch', 'export', 'add-dir', 'output-style', 'terminal-setup', 'keybindings',
    'privacy-settings', 'release-notes', 'upgrade', 'rate-limit-options', 'extra-usage', 'listen', 'voice', 'diff',
    'pr-comments', 'stats', 'tasks', 'bashes', 'files', 'copy', 'desktop', 'mobile', 'remote-control', 'teleport',
    'bridge', 'think', 'thinking', 'plan', 'auto', 'sandbox', 'bug', 'quit', 'exit', 'new', 'stash', 'approvals',
    'personality', 'collab', 'experimental', 'ps', 'clean', 'feedback', 'rollout', 'statusline',
))


def ts_us(iso):
    """ISO-8601 时间字符串 → 微秒级 UTC 纪元整数（无效返回 -1），跨时区（Z / +08:00）比较严格单调。"""
    dt = local_time(iso)
    return int(dt.timestamp() * 1_000_000) if dt else -1


def short_uid(uuid):
    """记录 uuid → 稳定短锚点前缀：兼容标准 UUID 前 8 位，并保留线性来源同偏移多记录的 _序号。"""
    if not uuid:
        return ''
    head = uuid.split('-', 1)[0]
    if len(head) > 8 and ('_' in head or '.' in head):
        return head.replace('.', '_')
    return uuid[:8]


def _unique_anchor(base, used):
    if not base:
        return ''
    u, k = base, 1
    while u in used:
        u = '%s_%d' % (base, k)
        k += 1
    used.add(u)
    return u


class UsageBucket:
    """统计页预聚合桶：用具名槽位替代 19 元位置数组，避免跨模块下标耦合。"""
    __slots__ = ('session', 'day', 'model', 'effort', 'n', 'inp', 'out', 'cr', 'cw',
                 'web', 'think', 'unpriced', 'p0', 'p1', 'p2', 'p3', 'p4', 'cost', 'tokens')

    def __init__(self, session, day, model, effort, inp, out, cr, cw, web, think, unpriced, p0, p1, p2, p3, p4, cost, tokens):
        self.session = session
        self.day = day
        self.model = model
        self.effort = effort
        self.n = 1
        self.inp = inp
        self.out = out
        self.cr = cr
        self.cw = cw
        self.web = web
        self.think = think
        self.unpriced = unpriced
        self.p0 = p0
        self.p1 = p1
        self.p2 = p2
        self.p3 = p3
        self.p4 = p4
        self.cost = cost
        self.tokens = tokens


DayHours = collections.namedtuple('DayHours', ('session', 'day', 'weekday', 'hours'))


def is_meta_cmd(text):
    """内置斜杠命令或不带参数的斜杠命令：不拿来当会话标题或摘要。"""
    s = (text or '').strip()
    if not s.startswith('/'):
        return False
    parts = s[1:].split(None, 1)
    if not parts or not META_CMD_RE.fullmatch(parts[0]):
        return False
    return len(parts) == 1 or parts[0].lower() in BUILTIN_CMDS


def prompt_text(r):
    return clean_prompt('\n\n'.join(b[1] for b in r['d']['b'] if b[0] == 'text'))


def is_prompt(r):
    """是不是你亲手发的一条消息（而不是工具结果、系统通知、压缩摘要）。"""
    d = r['d']
    if r['kind'] != 'user' or d.get('meta') or d.get('compact') or d.get('origin') not in (None, 'human'):
        return False
    if any(b[0] == 'res' for b in d['b']):
        return False
    text = prompt_text(r)
    if not text:
        return any(b[0] == 'img' for b in d['b'])
    return not (INTERRUPT.fullmatch(text) or text.startswith(NOTE_PREFIX) or text.startswith(AUTO_CONTINUE))


def find_abandoned(recs, links):
    """回退并改写消息后，旧的那一支仍留在记录里。返回 {uuid: 该分支起点的 uuid}。

    判据：接在同一条对话消息后面的、你亲手发的消息有两条以上，最晚的一条是现行的，其余各自带着的后续都是旧分支。
    “接在后面”要跳过中间只起连接作用的记录：旧的那条常常挂在一条钩子小结上，新的那条直接挂在上一条回复上。
    并行工具调用也会产生分叉，但分叉的不是用户消息，不会被误判。
    """
    by = {r['uuid']: r for r in recs if r['uuid']}
    children = collections.defaultdict(list)
    for u, p in links.items():
        if p:
            children[p].append(u)

    def anchor(u):
        p, hops = links.get(u), 0
        while p and p not in by and hops < 50:
            p, hops = links.get(p), hops + 1
        return p

    groups = collections.defaultdict(list)
    for r in recs:
        if r['uuid'] and is_prompt(r):
            a = anchor(r['uuid'])
            if a:
                groups[a].append(r)
    dead = {}
    for prompts in groups.values():
        if len(prompts) < 2:
            continue
        prompts.sort(key=lambda r: (ts_us(r['ts']), r['ts'] or ''))
        keep = prompt_text(prompts[-1])
        for r in prompts[:-1]:
            tree, stack = [], [r['uuid']]
            while stack:
                u = stack.pop()
                if u not in tree:
                    tree.append(u)
                    stack.extend(children.get(u, ()))
            # 原样重发、而且前一次什么都没来得及做：不算分支，交给 assemble 里的去重悄悄合并
            if prompt_text(r) == keep and not any(u in by and by[u]['kind'] == 'assistant' for u in tree):
                continue
            for u in tree:
                dead.setdefault(u, r['uuid'])
    return dead


def assemble(recs, links, own_ids, forked, has_branches=True, resolve_agent=None, clean_fn=clean_prompt):
    """按时间排好的记录 → 页面条目。线性来源（Codex / Gemini）没有改写分叉，直接跳过分叉图扫描。"""
    dead = find_abandoned(recs, links) if has_branches and links else {}
    items, tools = [], {}
    used_m, used_t = set(), set()
    target, branch = items, None
    n_user, marked = 0, not forked

    def norm_agents(raw):
        out = []
        for x in raw:
            if not isinstance(x, str) or not x:
                continue
            v = resolve_agent(x) if resolve_agent else x
            if v and v not in out:
                out.append(v)
        return out

    for r in recs:
        b = r.get('seg_branch') or dead.get(r['uuid'])
        if b != branch:
            branch = b
            if b:
                box = {'kind': 'branch', 'ts': r['ts'], 'items': []}
                items.append(box)
                target = box['items']
            else:
                target = items
        if not marked and not b and r['sid'] in own_ids:
            marked = True
            if items:
                items.append({'kind': 'fork', 'ts': r['ts']})
        kind, d, ts, raw_u = r['kind'], r['d'], r['ts'], short_uid(r['uuid'])
        ref = '%d.%d' % (r['file'], r['off'])
        prompt = None
        if kind == 'compact':
            target.append({'kind': 'compact', 'ts': ts, 'trigger': d.get('trigger'), 'pre': d.get('pre'), 'post': d.get('post')})
        elif kind == 'cmd':
            target.append({'kind': 'cmd', 'ts': ts, 'cmd': d.get('cmd') or '', 'args': d.get('args') or '', 'out': d.get('out') or ''})
        elif kind == 'queued':
            body = clean_fn('\n\n'.join(b[1] for b in d['b'] if b[0] == 'text'))
            imgs = ['%s.%d' % (ref, b[1]) for b in d['b'] if b[0] == 'img']
            if (body or imgs) and not body.startswith(NOTE_PREFIX):
                prompt = {'kind': 'user', 'ts': ts, 'u': _unique_anchor(raw_u, used_m), 'text': body, 'imgs': imgs, 'queued': True}
        elif kind == 'user':
            texts, imgs = [], []
            for blk in d['b']:
                if blk[0] == 'text':
                    texts.append(blk[1])
                elif blk[0] == 'img':
                    imgs.append('%s.%d' % (ref, blk[1]))
                elif blk[0] == 'res':
                    tu = tools.get(blk[1])
                    if tu:
                        raw_res = list(blk[9]) if len(blk) > 9 and isinstance(blk[9], list) else ([blk[8]] if blk[8] else [])
                        res_ags = norm_agents(raw_res)
                        merged = list(res_ags)
                        for x in tu.get('agents') or ():
                            if x not in merged:
                                merged.append(x)
                        ag0 = merged[0] if merged else None
                        tu.update(res='%s.%d' % (ref, blk[2]), preview=blk[3], size=blk[4], error=blk[6], ru=raw_u,
                                  imgs=['%s.%d.%d' % (ref, blk[2], j) for j in blk[5]], local=blk[7], agent=ag0, agents=merged)
                        if res_ags and not tu.get('rel'):
                            tu['rel'] = 'spawn'
                        tu['nimg'] = len(tu['imgs']) + len(tu['local'])
            if d.get('meta'):
                continue
            body = clean_fn('\n\n'.join(texts)) if texts else ''
            if not body and not imgs:
                continue
            if INTERRUPT.fullmatch(body):
                target.append({'kind': 'stop', 'ts': ts})
            elif d.get('compact'):
                target.append({'kind': 'summary', 'ts': ts, 'u': _unique_anchor(raw_u, used_m), 'text': body})
            elif d.get('origin') in ('task-notification', 'peer') or body.startswith(NOTE_PREFIX):
                note_ags = norm_agents(d.get('agents') or ())
                item = {'kind': 'note', 'ts': ts, 'text': body, 'origin': d.get('origin') or ''}
                if note_ags:
                    item['agents'] = note_ags
                for pk in ('peer_from', 'peer_to', 'peer_msg'):
                    if d.get(pk):
                        item[pk] = d[pk]
                target.append(item)
            elif body.startswith(AUTO_CONTINUE):
                target.append({'kind': 'auto', 'ts': ts})
            else:
                prompt = {'kind': 'user', 'ts': ts, 'u': _unique_anchor(raw_u, used_m), 'text': body, 'imgs': imgs, 'queued': False}
        elif kind == 'assistant':
            for blk in d['b']:
                if blk[0] == 'text':
                    target.append({'kind': 'notice' if d.get('synthetic') else 'asst', 'ts': ts,
                                   'u': _unique_anchor(raw_u, used_m), 'text': blk[1].strip()})
                elif blk[0] == 'think':
                    target.append({'kind': 'think', 'ts': ts, 'text': blk[1]})
                elif blk[0] == 'use':
                    extra = blk[5] or {}
                    raw_use = list(extra.get('agent_refs') or ())
                    if extra.get('agent_ref'):
                        raw_use.insert(0, extra['agent_ref'])
                    use_ags = norm_agents(raw_use)
                    tu_u = _unique_anchor(raw_u, used_t)
                    tu = {'name': blk[2], 'hint': blk[3], 'use': '%s.%d' % (ref, blk[4]), 'res': None, 'preview': '',
                          'size': 0, 'nimg': 0, 'error': False, 'u': tu_u, 'ru': '', 'imgs': [], 'local': [],
                          'agent': use_ags[0] if use_ags else None, 'agents': use_ags, 'paths': extra.get('paths')}
                    for ek in ('rel', 'plan', 'web', 'peer_to', 'peer_msg'):
                        if extra.get(ek) is not None:
                            tu[ek] = extra[ek]
                    tools[blk[1]] = tu
                    if 'files' in extra:        # 发给你的文件单独成一条，不埋在工具调用里
                        target.append({'kind': 'sent', 'ts': ts, 'u': tu_u, 'caption': extra['caption'],
                                       'files': [(path, '%s.%d.%d' % (ref, blk[4], k)) for k, path in enumerate(extra['files'])]})
                    elif target and target[-1]['kind'] == 'tools':
                        target[-1]['tools'].append(tu)
                    else:
                        target.append({'kind': 'tools', 'ts': ts, 'tools': [tu]})
        if prompt:
            # 发出后被中断、应用重启会话又原样重发的同一条消息，只保留后一条
            j = len(target) - 1
            while j >= 0 and target[j]['kind'] in ('stop', 'note', 'think', 'notice'):
                j -= 1
            if j >= 0 and target[j]['kind'] == 'user' and target[j]['text'] == prompt['text']:
                if target is items:
                    n_user -= 1
                target[j:] = [x for x in target[j + 1:] if x['kind'] != 'stop']
            if target is items:
                n_user += 1
                prompt['n'] = n_user
            target.append(prompt)
    # 清理分段截断产出的空旧分支，或未产生任何回复/工具且与下一段首问完全相同的纯中断重试
    if any(it['kind'] == 'branch' for it in items):
        cleaned = []
        n_it = len(items)
        for idx, it in enumerate(items):
            if it['kind'] == 'branch':
                bitems = it['items']
                if not any(x['kind'] in ('user', 'asst', 'tools', 'think', 'sent') for x in bitems):
                    continue
                busers = [x for x in bitems if x['kind'] == 'user']
                if (len(busers) == 1 and not busers[0].get('imgs')
                        and not any(x['kind'] in ('asst', 'tools', 'sent') for x in bitems)):
                    nxt_u = next((x for x in items[idx + 1:n_it] if x['kind'] == 'user'), None)
                    if nxt_u and nxt_u['text'] == busers[0]['text']:
                        continue
            cleaned.append(it)
        items = cleaned
    return items


def stats(items, forked=False):
    prompts = [it for it in items if it['kind'] == 'user']
    stamps = [it['ts'] for it in items if it.get('ts')]
    changed = collections.OrderedDict()         # 路径 → [次数, 第一次修改的锚点]
    names = collections.Counter()
    shots = 0
    for it in items:
        for t in it['tools'] if it['kind'] == 'tools' else ():
            names[t['name']] += 1
            shots += t['nimg']
            if t['name'] in EDIT_TOOLS:
                for path in t.get('paths') or ([t['hint']] if t['hint'] else []):
                    changed.setdefault(path, [0, t['u']])[0] += 1
    sent = [it for it in items if it['kind'] == 'sent']
    if sent:
        names['SendUserFile'] += len(sent)
    # 统计页按天汇总提问和工具调用次数；复刻会话只计复刻点之后的（按 UTC 分钟前缀缓存本地日期，免除十万级重复时区转换）
    day_counts = {}
    min_dk = {}
    fork_i = next((i for i, it in enumerate(items) if it['kind'] == 'fork'), None) if forked else None
    for it in items[fork_i + 1:] if fork_i is not None else items:
        k = it['kind']
        if k not in ('user', 'tools'):
            continue
        ts = it.get('ts')
        if not ts:
            continue
        if len(ts) >= 17 and ts[-1] == 'Z' and ts[10] == 'T' and ts[13] == ':':
            mk = ts[:16]
            dk = min_dk.get(mk)
            if dk is None:
                dt = local_time(mk + ':00Z')
                dk = dt.date().isoformat() if dt else ''
                min_dk[mk] = dk
        else:
            dt = local_time(ts)
            dk = dt.date().isoformat() if dt else ''
        if not dk:
            continue
        slot = day_counts.get(dk)
        if slot is None:
            slot = [0, 0]
            day_counts[dk] = slot
        if k == 'user':
            slot[0] += 1
        else:
            slot[1] += len(it['tools'])
    line = lambda it: it['text'][:160].replace('\n', ' ')
    first = next((it for it in prompts if not is_meta_cmd(it['text'])), prompts[0] if prompts else None)
    # 列表里显示“最近在做什么”：取最后一条有内容的提问，跳过斜杠命令和“继续”“Try again”这类
    real = [it for it in prompts if not is_meta_cmd(it['text'])]
    pool = real or prompts
    recent = next((it for it in reversed(pool) if len(it['text'].strip()) >= 12), pool[-1] if pool else None)
    return {'n_user': len(prompts), 'n_asst': sum(1 for it in items if it['kind'] == 'asst'),
            'changed': [(path, n, u) for path, (n, u) in changed.items()],
            'n_tools': sum(names.values()), 'tool_counts': names.most_common(),
            'n_shots': shots, 'n_images': sum(len(it['imgs']) for it in prompts),
            'n_sent': sum(len(it['files']) for it in sent),
            'n_compact': sum(1 for it in items if it['kind'] == 'compact'),
            'n_branch': sum(1 for it in items if it['kind'] == 'branch'),
            'first': min(stamps, key=lambda x: (ts_us(x), x)) if stamps else '',
            'last': max(stamps, key=lambda x: (ts_us(x), x)) if stamps else '',
            'first_prompt': line(first) if first else '', 'last_prompt': line(recent) if recent else '',
            'day_counts': day_counts}


def _short_folder(folder, cwd, keep=70):
    if not folder:
        return ''
    if cwd and folder.replace('\\', '/').lower() == cwd.replace('\\', '/').rstrip('/').lower():
        return ''
    prefix = (cwd.replace('/', '\\').rstrip('\\').lower() + '\\') if cwd else ''
    if prefix and folder.replace('/', '\\').rstrip('\\').lower().startswith(prefix):
        folder = folder[len(cwd.rstrip('\\/')) + 1:]
    return folder if len(folder) <= keep else '…' + folder[-keep:]


def _format_changed_info(changed, cwd):
    out = []
    for path, n, u in changed or ():
        name = re.split(r'[\\/]', path)[-1]
        folder = path[:len(path) - len(name)].rstrip('\\/')
        out.append({
            'path': path,
            'name': name or path,
            'folder': _short_folder(folder, cwd),
            'count': n,
            'anchor': ('t-' + u) if u else '',
        })
    return out


def _extract_plan_and_web(items):
    """从主干工具调用流还原最新任务进度（update_steps / update_plan / TodoWrite / TaskCreate+TaskUpdate）与网页检索来源。"""
    plan_title = ''
    plan_items = []     # [[title, status], ...]，删除项置为 None
    task_idx = {}       # task_id -> index in plan_items
    next_seq = 1
    webs, seen_web = [], set()

    for it in items:
        if it['kind'] != 'tools':
            continue
        for t in it['tools']:
            p = t.get('plan')
            if isinstance(p, dict):
                op = p.get('op')
                if op == 'set':
                    if p.get('title'):
                        plan_title = p['title']
                    plan_items = [[str(lbl), str(st)] for lbl, st in (p.get('items') or ()) if lbl]
                    task_idx.clear()
                    next_seq = len(plan_items) + 1
                elif op == 'add':
                    m = TASK_ID_RE.search(t.get('preview') or '')
                    tid = m.group(1) if m else str(next_seq)
                    next_seq = max(next_seq + 1, (int(tid) + 1) if tid.isdigit() else next_seq + 1)
                    task_idx[tid] = len(plan_items)
                    plan_items.append([str(p.get('title') or ''), 'pending'])
                elif op == 'upd':
                    tid = str(p.get('id') or '').strip()
                    idx = task_idx.get(tid)
                    if idx is None and tid.isdigit():
                        cand = int(tid) - 1
                        if 0 <= cand < len(plan_items):
                            idx = cand
                    st_val = p.get('status') or ''
                    new_t = str(p.get('title') or '').strip()
                    if idx is not None and 0 <= idx < len(plan_items):
                        if st_val == 'deleted':
                            plan_items[idx] = None
                        elif plan_items[idx] is not None:
                            if st_val:
                                plan_items[idx][1] = st_val
                            if new_t:
                                plan_items[idx][0] = new_t
                    elif st_val != 'deleted' and new_t:
                        if tid:
                            task_idx[tid] = len(plan_items)
                        plan_items.append([new_t, st_val or 'pending'])
                elif op == 'step':
                    def parse_step_ref(val):
                        if val is None or isinstance(val, bool):
                            return 'ignore', None
                        if isinstance(val, int):
                            return 'idx', val - 1
                        if isinstance(val, str):
                            s = val.strip()
                            if not s or s.lower() in ('true', 'false'):
                                return 'ignore', None
                            num_s = s[1:] if (s.startswith('#') and len(s) > 1) else s
                            if num_s.isdigit():
                                return 'idx', int(num_s) - 1
                            return 'title', s
                        return 'ignore', None

                    def apply_step_status(ref_val, status_val):
                        kind, val = parse_step_ref(ref_val)
                        if kind == 'idx':
                            if 0 <= val < len(plan_items) and plan_items[val] is not None:
                                plan_items[val][1] = status_val
                        elif kind == 'title':
                            hit = next((e for e in plan_items if e and e[0].lower() == val.lower()), None)
                            if hit:
                                hit[1] = status_val
                            else:
                                plan_items.append([val, status_val])

                    done_raw = p.get('done')
                    done_list = done_raw if isinstance(done_raw, list) else ([done_raw] if done_raw is not None else [])
                    has_explicit_done = False
                    for dv in done_list:
                        k_d, _ = parse_step_ref(dv)
                        if k_d != 'ignore':
                            has_explicit_done = True
                            apply_step_status(dv, 'done')

                    adv_raw = p.get('advance')
                    if adv_raw is True or (isinstance(adv_raw, str) and adv_raw.strip().lower() == 'true'):
                        last_i = -1
                        for idx_i, e in enumerate(plan_items):
                            if e and e[1] == 'in_progress':
                                e[1] = 'done'
                                last_i = idx_i
                        start_scan = last_i + 1 if last_i >= 0 else 0
                        picked = False
                        for idx_i in range(start_scan, len(plan_items)):
                            e = plan_items[idx_i]
                            if e and e[1] == 'pending':
                                e[1] = 'in_progress'
                                picked = True
                                break
                        if not picked and start_scan > 0:
                            for idx_i in range(0, start_scan):
                                e = plan_items[idx_i]
                                if e and e[1] == 'pending':
                                    e[1] = 'in_progress'
                                    break
                    elif isinstance(adv_raw, str) and adv_raw.strip():
                        if not has_explicit_done:
                            for e in plan_items:
                                if e and e[1] == 'in_progress':
                                    e[1] = 'done'
                        apply_step_status(adv_raw, 'in_progress')

                    st_raw = p.get('start')
                    k_s, _ = parse_step_ref(st_raw)
                    if k_s != 'ignore':
                        if k_s == 'title' and not has_explicit_done and not adv_raw:
                            for e in plan_items:
                                if e and e[1] == 'in_progress':
                                    e[1] = 'done'
                        apply_step_status(st_raw, 'in_progress')
            w = t.get('web')
            if isinstance(w, dict) and len(webs) < 60:
                wkey = (w.get('kind') or 'search', (w.get('url') or w.get('title') or '').lower())
                if wkey[1] and wkey not in seen_web:
                    seen_web.add(wkey)
                    webs.append({
                        'title': w.get('title') or '',
                        'url': w.get('url') or '',
                        'domain': w.get('domain') or '',
                        'kind': w.get('kind') or 'search',
                        'anchor': ('t-' + t['u']) if t.get('u') else '',
                    })

    active_plan = [{'title': e[0], 'status': e[1]} for e in plan_items if e and e[0]]
    plan = None
    if active_plan:
        done_n = sum(1 for x in active_plan if x['status'] == 'done')
        plan = {'title': plan_title or '任务进度', 'done': done_n, 'total': len(active_plan), 'items': active_plan}
    return plan, webs


def _fmt_collab_time(iso):
    dt = local_time(iso)
    return dt.strftime('%Y-%m-%d %H:%M:%S') if dt else (str(iso or '')[:19])


def summary(rows):
    """一组回复的用量（index.usage 的行）→ 合计、费用、缓存命中率，按模型和推理强度分组。可以直接转成 JSON。"""
    total, models, efforts = pricing.Tally(), {}, {}
    for r in rows:
        p = pricing.row_parts(r)
        total.add(r, p)
        models.setdefault(r['model'] or '', pricing.Tally()).add(r, p)
        efforts.setdefault(r['effort'] or '', pricing.Tally()).add(r, p)
    out = total.json()
    out['unpriced_models'] = [pricing.model_name(m) or m for m, t in sorted(models.items(), key=lambda kv: -kv[1].n)
                              if m and t.unpriced]
    out['models'] = [dict(t.json(), model=m, name=pricing.model_name(m) or '未记录模型', priced=bool(pricing.key(m)))
                     for m, t in sorted(models.items(), key=lambda kv: (-kv[1].cost, -kv[1].n))]
    out['efforts'] = [dict(t.json(), effort=e) for e, t in sorted(efforts.items(), key=lambda kv: -kv[1].n)]
    return out


class Session:
    # 两种来源共有的字段：Claude 的会话不填 Codex 才有的几项，反之亦然
    DEFAULTS = dict(src='claude', parent=None, parent_id=None, unlisted=False, orphan=False, archived=False, created=0,
                    record_title=None, file_title=None, model='', effort='', permission='', turns=None, branches=(),
                    account='', org='', store='', agent_files=(), agent_ids=(), running_agents=0,
                    is_swarm=False, swarm_title='', version='', origin='', status=None)

    def __init__(self, **kw):
        self.__dict__.update(self.DEFAULTS)
        self.__dict__.update(kw)
        self.status = self.status or {k: '' for k in ('status_category', 'status_detail', 'needs_action')}


def first_line(text, n=80):
    """很长的标题（Codex 拿整条首问当标题）只取第一行，去掉 Markdown 的标题记号。"""
    for line in (text or '').split('\n'):
        line = re.sub(r'^\s*#+\s*', '', line).strip()
        if line:
            return line[:n]
    return ''


def project(cwd):
    # 没选文件夹就开始的会话（空路径或桌面应用建的 scratch-workspaces 临时目录）统一归入“无文件夹”
    return '无文件夹' if not cwd or 'scratch-workspaces' in cwd else (os.path.basename(cwd.rstrip('\\/')) or cwd or '无文件夹')


def _resolve_ancestor(cid, get_parent, known):
    """沿父指针向上追最多 8 层，返回已知文件集合里最高层的祖先会话 ID（防成环）。"""
    cur, anc, seen = cid, None, {cid}
    for _ in range(8):
        pid = get_parent(cur) or ''
        if not pid or pid in seen:
            break
        seen.add(pid)
        if pid in known:
            anc = pid
        cur = pid
    return anc


def _agent_summary(ag_files, agent_meta):
    ids = tuple(dict.fromkeys(re.sub(r'^agent-', '', a['cli']) for a in ag_files))
    running = sum(1 for aid in ids if (agent_meta.get(aid) or {}).get('state') == 'running')
    return ids, running


def _segment_cutoffs(files):
    """根据相邻后续分段 ctx.history_base.end_byte_offset 计算前一段的主干字节截断点 {file_id: cutoff}。"""
    if len(files) < 2:
        return {}
    ctxs = [load_json_dict(f.get('ctx')) for f in files]
    cutoffs = {}
    cum_trunk = 0
    for i in range(len(files) - 1):
        f_cur = files[i]
        cur_lim = f_cur['off'] or f_cur['size'] or 0
        nxt_hb = ctxs[i + 1].get('history_base')
        raw_cut = nxt_hb.get('end_byte_offset') if isinstance(nxt_hb, dict) else None
        cut = None
        if isinstance(raw_cut, int) and not isinstance(raw_cut, bool) and raw_cut >= 0:
            if raw_cut <= cur_lim:
                cut = raw_cut
            elif cum_trunk > 0 and 0 <= raw_cut - cum_trunk <= cur_lim:
                cut = raw_cut - cum_trunk
        if cut is not None:
            cutoffs[f_cur['id']] = cut
            cum_trunk += cut
        else:
            cum_trunk += cur_lim
    return cutoffs


@dataclasses.dataclass(frozen=True)
class _CatalogSnap:
    """不可变目录快照：构建完毕后一次性原子替换引用，读请求无需持锁、无并发清空竞态。"""
    ver: int = 0
    sessions: list = dataclasses.field(default_factory=list)
    by_page: dict = dataclasses.field(default_factory=dict)
    by_cli: dict = dataclasses.field(default_factory=dict)
    owner: dict = dataclasses.field(default_factory=dict)
    agents: dict = dataclasses.field(default_factory=dict)
    agent_files_by_id: dict = dataclasses.field(default_factory=dict)
    agent_labels: dict = dataclasses.field(default_factory=dict)
    agent_meta: dict = dataclasses.field(default_factory=dict)
    agent_paths: dict = dataclasses.field(default_factory=dict)
    agent_file_owner: dict = dataclasses.field(default_factory=dict)
    children_of: dict = dataclasses.field(default_factory=dict)
    accounts: dict = dataclasses.field(default_factory=dict)
    swarms: dict = dataclasses.field(default_factory=dict)


class Catalog:
    def __init__(self, index):
        self.index = index
        self.sources = index.sources
        pricing.configure(self.sources.home)
        self._refresh_lock = threading.Lock()
        self._cache_lock = threading.RLock()
        self.lock = self._cache_lock
        self.checked = 0
        self.inputs = None
        self._index_epoch = index.epoch
        self._snap = _CatalogSnap()
        self._merged, self._content, self._collab = _LRU(), _LRU(), _LRU()
        self._summaries = {}
        self._disk_cache = None
        self._usage_snap = None
        self._quota_cache = None
        self._claude_quota_cache = None
        self._state_cache = None

    @property
    def _build_ver(self):
        return self._snap.ver

    @property
    def sessions(self):
        return self._snap.sessions

    @property
    def by_page(self):
        return self._snap.by_page

    @property
    def by_cli(self):
        return self._snap.by_cli

    @property
    def owner(self):
        return self._snap.owner

    @property
    def agents(self):
        return self._snap.agents

    @property
    def agent_labels(self):
        return self._snap.agent_labels

    @property
    def agent_meta(self):
        return self._snap.agent_meta

    @property
    def agent_paths(self):
        return self._snap.agent_paths

    @property
    def agent_file_owner(self):
        return self._snap.agent_file_owner

    @property
    def children_of(self):
        return self._snap.children_of

    @property
    def accounts(self):
        return self._snap.accounts

    def refresh(self, progress=None, force=False):
        """与磁盘同步，返回有没有变化。两秒内的重复调用直接跳过（force 不跳过）；同步期间不阻塞任何读路径。"""
        if not force and time.time() - self.checked < 2:
            return False
        with self._refresh_lock:
            if not force and time.time() - self.checked < 2:
                return False
            prev_epoch = self._index_epoch
            with self.sources.scan_cycle():
                changed = self.index.sync(progress) > 0
                # 各来源元数据均按文件状态指纹缓存并保持对象引用，未变化时比较极快
                inputs = (self.sources.app_sessions(), self.sources.codex_threads(), self.sources.account_hints(),
                          self.sources.claude_sidecars(), self.sources.gemini_summaries(), self.sources.gemini_projects(),
                          self.sources.gemini_swarms())
            epoch_changed = self.index.epoch != prev_epoch
            if changed or epoch_changed or self.inputs is None or any(a is not b and a != b for a, b in zip(inputs, self.inputs)):
                self.inputs = inputs
                self._index_epoch = self.index.epoch
                snap = self._build_snap(self._snap.ver + 1, *inputs)
                with self._cache_lock:
                    if epoch_changed:
                        self._disk_cache = None
                        self._merged.clear()
                        self._content.clear()
                        self._summaries.clear()
                    self._collab.clear()
                    self._snap = snap
                    self._usage_snap = None
                    self._quota_cache = None
                    self._state_cache = None
                changed = True
            self.checked = time.time()
            return changed

    def _build_snap(self, ver, apps, threads, hints, sidecars=({}, {}, {}), gemini_meta=None, gemini_projs=None, swarms=None):
        jobs, custom_titles, agent_metas = (sidecars + ({},))[:3]
        gemini_meta, gemini_projs, swarms = gemini_meta or {}, gemini_projs or {}, swarms or {}
        nonempty = self.index.nonempty_files()
        files, codex_files, gemini_files, agents_of = {}, [], [], collections.defaultdict(list)
        agents, agent_files_by_id, agent_labels, agent_meta, agent_paths = (
            {}, collections.defaultdict(list), {}, {}, collections.defaultdict(dict))
        ag_reg = (agents, agent_files_by_id, agent_labels, agent_meta, agent_paths)
        for f in self.index.files():
            if f['src'] == 'codex':
                codex_files.append(f)
            elif f['src'] == 'gemini':
                gemini_files.append(f)
            elif providers.get(f['src']).is_agent_file(f['path']):  # 子代理的记录不是独立会话，按编号挂到调用它的地方
                aid = re.sub(r'^agent-', '', f['cli'])
                parent_cli = os.path.basename(os.path.dirname(os.path.dirname(f['path'])))
                agents[aid] = f
                agent_files_by_id[aid].append(f)
                agents_of[parent_cli].append(f)
                fctx = load_json_dict(f['ctx'])
                am = agent_metas.get(aid) or {}
                lbl = (am.get('description') or fctx.get('agent_name') or am.get('agentType') or '').strip()
                if lbl:
                    agent_labels[aid] = lbl
                    agent_paths[parent_cli].setdefault('name:' + lbl.lower(), aid)
                if fctx.get('agent_name'):
                    agent_paths[parent_cli].setdefault('name:' + str(fctx['agent_name']).strip().lower(), aid)
                agent_meta[aid] = {
                    'model': fctx.get('model') or am.get('model') or '',
                    'effort': fctx.get('effort') or '',
                    'state': 'finished' if am.get('finished') else '',
                    'role': am.get('agentType') or '',
                    'path': '',
                    'parent': '',
                    'origin': fctx.get('entrypoint') or '',
                    'version': fctx.get('version') or '',
                    'ts': fctx.get('ts') or '',
                }
            else:
                files[f['cli']] = f

        taken = set()

        def page(key):
            n = 8
            while key[:n] in taken and n < len(key):
                n += 1
            taken.add(key[:n])
            return key[:n]

        sessions_map = {}
        self._build_claude(sessions_map, files, apps, jobs, custom_titles, agents_of, nonempty, page, agent_meta)
        self._build_codex(sessions_map, codex_files, threads, agents_of, nonempty, page, ag_reg)
        self._build_gemini(sessions_map, gemini_files, gemini_meta, gemini_projs, agents_of, nonempty, page, ag_reg, swarms)
        children_of = collections.defaultdict(list)
        for s in sessions_map.values():
            p = sessions_map.get(s.parent_id)
            s.parent = p if p is not s else None
            if s.parent:
                children_of[s.parent.id].append(s)
        accounts = self._build_accounts(sessions_map.values(), *hints)
        sessions_list = list(sessions_map.values())
        by_page = {s.page: s for s in sessions_list}
        owner, by_cli, agent_file_owner = {}, {}, {}
        for s in sorted(sessions_list, key=lambda s: s.created):
            for f in s.files:
                owner.setdefault(f['id'], s)
            for i in s.cli_ids:
                by_cli.setdefault(i, s)
            for a in s.agent_files:
                agent_file_owner.setdefault(a['id'], s)
                if a['src'] in ('gemini', 'codex'):
                    by_cli.setdefault(a['cli'], s)
        return _CatalogSnap(
            ver=ver, sessions=sessions_list, by_page=by_page, by_cli=by_cli, owner=owner,
            agents=agents, agent_files_by_id=dict(agent_files_by_id), agent_labels=agent_labels, agent_meta=agent_meta,
            agent_paths=dict(agent_paths), agent_file_owner=agent_file_owner, children_of=dict(children_of),
            accounts=accounts, swarms=swarms,
        )

    def _build_claude(self, sessions, files, apps, jobs, custom_titles, agents_of, nonempty, page, agent_meta):
        raw, used = {}, set()
        for sid, r in apps.items():
            ids = []
            for i in list(r.get('priorCliSessionIds') or []) + [r.get('cliSessionId')]:
                if i and i not in ids:
                    ids.append(i)
            used.update(ids)
            raw[sid] = (r, ids)
        for cli in files:       # 桌面应用清单里没有的记录（终端 CLI 的会话，或桌面应用里已移除清单的会话）各自成一个会话
            if cli not in used:
                raw['file_' + cli] = ({'_unlisted': True}, [cli])
        for sid in sorted(raw):
            r, ids = raw[sid]
            own = [files[i] for i in ids if i in files]
            if not own:
                continue
            unlisted = bool(r.get('_unlisted'))
            # 跳过完全没有对话记录也没有用量的未登记空占位文件（如仅含 file-history-snapshot 的 200B 空文件）
            if unlisted and not any(f['id'] in nonempty for f in own):
                continue
            fctx = {}
            for f in own:
                fctx.update(load_json_dict(f['ctx']))
            entrypoint = fctx.get('entrypoint') or ''
            # 只有桌面应用建的会话（entrypoint 是桌面应用）却不在桌面应用清单里，才提示“不在应用列表中”；CLI 本来就不写那份清单
            orphan = unlisted and entrypoint in DESKTOP_ENTRYPOINTS
            job = jobs.get(ids[-1])
            # claude agents 的后台会话（sessionKind='bg'）按 Ctrl+X 删除后会删掉 jobs/<id>/state.json，只留 .jsonl，在 CLI 里不再列出
            archived = bool(r.get('isArchived')) or (
                unlisted and ((fctx.get('kind') == 'bg' and job is None) or bool(fctx.get('suppressed'))))
            has_sidecar = next((i for i in reversed(ids) if i in custom_titles), None)
            custom_title = custom_titles[has_sidecar] if has_sidecar is not None else (fctx.get('custom_title') or '')
            job_title = (job.get('name') or '') if job else ''
            file_title = (fctx.get('agent_name') or custom_title or job_title or fctx.get('ai_title')
                          or fctx.get('summary') or own[-1]['title'] or None)
            cwd = r.get('cwd') or own[-1]['cwd'] or ''
            status = r.get('postTurnSummary') if isinstance(r.get('postTurnSummary'), dict) else {}
            branches = [b.split('\x00')[-1] for b in r.get('writtenBranches') or [] if isinstance(b, str)]
            if not branches and fctx.get('branch'):
                branches = [fctx['branch']]
            ag_files = [a for i in ids for a in agents_of.get(i, ())]
            ag_ids, ag_run = _agent_summary(ag_files, agent_meta)
            sessions[sid] = Session(
                id=sid, page=page(re.sub(r'^(local_|file_)', '', sid).replace('-', '')), record_title=r.get('title'),
                file_title=file_title, cwd=cwd, proj=project(cwd), archived=archived,
                created=r.get('createdAt') or 0, parent_id=r.get('forkedFromSessionId'), cli_ids=ids, files=own,
                unlisted=unlisted, orphan=orphan, size=sum(f['size'] for f in own),
                agent_files=ag_files, agent_ids=ag_ids, running_agents=ag_run,
                account=r.get('_account') or fctx.get('account') or '', org=r.get('_org') or own[-1]['org'] or '',
                store=r.get('_store') or '',
                # 以下只用于“详情”：应用或 CLI 记下的设置、版本、入口和最近状态
                model=r.get('model') or fctx.get('model') or '', effort=r.get('effort') or fctx.get('effort') or '',
                permission=r.get('permissionMode') or fctx.get('permission') or '',
                turns=r.get('completedTurns'), version=fctx.get('version') or '', origin=entrypoint,
                branches=branches,
                status={k: str(status.get(k) or '') for k in ('status_category', 'status_detail', 'needs_action')})

    def _build_codex(self, sessions, codex_files, threads, agents_of, nonempty, page, ag_reg):
        agents, agent_files_by_id, agent_labels, agent_meta, agent_paths = ag_reg
        by_tid = collections.defaultdict(list)
        for f in codex_files:
            ctx = load_json_dict(f['ctx'])
            tid = ctx.get('sid') or f['cli']
            by_tid[tid].append((f, ctx))

        grouped = []
        codex_by_id = {}
        parent_of = {}
        for tid, segs in by_tid.items():
            t = threads.get(tid) or {}
            rpath = str(t.get('rollout_path') or '').strip()
            rbase = os.path.basename(rpath.replace('\\', '/')).lower() if rpath else ''
            segs.sort(key=lambda fc: (
                1 if (rbase and os.path.basename(fc[0]['path']).lower() == rbase) else 0,
                1 if ((fc[1].get('history_base') or {}).get('thread_id') == tid or fc[1].get('seg')) else 0,
                ts_us(fc[1].get('meta_ts')) if fc[1].get('meta_ts') else -1,
                os.path.basename(fc[0]['path']).lower(),
                fc[0]['id'],
            ))
            own_files = [fc[0] for fc in segs]
            mctx = {}
            for _f, c in segs:
                for k, v in c.items():
                    if v in (None, '', {}, []):
                        continue
                    if k in ('cwd', 'acct', 'origin', 'source', 'parent', 'agent_path', 'agent_role', 'agent_name',
                             'agent_nick', 'forked_from', 'meta_ts'):
                        mctx.setdefault(k, v)
                    else:
                        mctx[k] = v
            codex_by_id[tid] = own_files[-1]
            pid = t.get('_parent') or mctx.get('parent') or ''
            if pid:
                parent_of[tid] = pid
            grouped.append((own_files, segs, mctx, tid, t))

        codex_roots = []
        for own_files, segs, ctx, tid, t in grouped:
            anc = _resolve_ancestor(tid, parent_of.get, codex_by_id)
            if anc:
                agents[tid] = own_files[-1]
                agent_files_by_id[tid] = own_files
                agents_of[anc].extend(own_files)
                apath = (t.get('_agent_path') or ctx.get('agent_path') or '').strip()
                nick = (t.get('_agent_nick') or t.get('agent_nickname') or ctx.get('agent_nick') or '').strip()
                role = (ctx.get('agent_role') or t.get('_agent_role') or t.get('agent_role') or '').strip()
                lbl = (codex_mod.agent_label(apath, nick, role)
                       or t.get('_agent_name') or ctx.get('agent_name') or t.get('name') or '').strip()
                if lbl:
                    agent_labels[tid] = lbl
                if apath:
                    agent_paths[anc][apath.lower()] = tid
                    short = apath.rsplit('/', 1)[-1].lower()
                    if short and short != 'root':
                        agent_paths[anc].setdefault(short, tid)
                if lbl:
                    agent_paths[anc].setdefault(lbl.lower(), tid)
                    agent_paths[anc].setdefault('name:' + lbl.lower(), tid)
                if nick:
                    agent_paths[anc].setdefault(nick.lower(), tid)
                    agent_paths[anc].setdefault('name:' + nick.lower(), tid)
                direct_p = parent_of.get(tid) or ''
                agent_meta[tid] = {
                    'model': t.get('model') or ctx.get('model') or '',
                    'effort': t.get('reasoning_effort') or ctx.get('effort') or '',
                    'state': '',
                    'role': role,
                    'path': apath,
                    'parent': direct_p if (direct_p and direct_p != anc and direct_p in codex_by_id) else '',
                    'origin': ctx.get('origin') or t.get('originator') or '',
                    'version': ctx.get('version') or t.get('cli_version') or '',
                    'ts': ctx.get('ts') or '',
                }
            else:
                codex_roots.append((own_files, segs, ctx, tid, t))

        for own_files, segs, ctx, tid, t in codex_roots:
            ag_list = agents_of.get(tid, [])
            if not any(f['id'] in nonempty for f in own_files) and not any(a['id'] in nonempty for a in ag_list):
                continue
            ag_ids, ag_run = _agent_summary(ag_list, agent_meta)
            cwd = re.sub(r'^\\\\\?\\', '', ctx.get('cwd') or t.get('cwd')
                         or next((f['cwd'] for f in own_files if f['cwd']), '') or '')
            h = tid.replace('-', '')
            t_name = (t.get('name') or '').strip()
            raw_tt = (t.get('title') or '').strip()
            t_title = '' if codex_mod.injected(raw_tt) else codex_mod.clean_prompt(raw_tt)
            clean_t = '' if (not t_title or codex_mod.injected(t_title) or is_meta_cmd(t_title)) else first_line(t_title)
            file_title = next((f['title'] for f in reversed(own_files) if f['title']), None)
            perm = codex_mod.clean_approval(t.get('approval_mode') or ctx.get('approval') or '')
            proj = project(cwd) if cwd else (t.get('_project_name') or '无文件夹')
            fork_tid = str(t.get('forked_from_id') or ctx.get('forked_from') or '').strip()
            if not fork_tid:
                hb_tid = str(((segs[0][1].get('history_base') or {}).get('thread_id')) or '').strip()
                if hb_tid and hb_tid != tid:
                    fork_tid = hb_tid
            parent_sid = ('codex_' + fork_tid) if fork_tid and fork_tid != tid else None
            sessions['codex_' + tid] = Session(
                # 线程 ID 的开头是时间，挨着建的几个线程开头相同；页面编号取末尾随机的那段
                src='codex', id='codex_' + tid, page=page(h[20:] + h[:20]), parent_id=parent_sid,
                record_title=t_name or file_title or clean_t or None, file_title=file_title, cwd=cwd, proj=proj,
                archived=bool(t.get('archived')) or all('archived_sessions' in f['path'] for f in own_files),
                created=t.get('created_at_ms') or 0,
                cli_ids=[tid], files=own_files, size=sum(f['size'] for f in own_files),
                agent_files=ag_list, agent_ids=ag_ids, running_agents=ag_run,
                account=t.get('creator_account_id') or ctx.get('acct') or '',
                model=t.get('model') or ctx.get('model') or '', effort=t.get('reasoning_effort') or ctx.get('effort') or '',
                permission=perm, branches=[b for b in [t.get('git_branch') or ctx.get('branch')] if b],
                version=ctx.get('version') or t.get('cli_version') or '', origin=ctx.get('origin') or t.get('originator') or '')

    def _build_gemini(self, sessions, gemini_files, gemini_meta, gemini_projs, agents_of, nonempty, page, ag_reg, swarms=None):
        agents, agent_files_by_id, agent_labels, agent_meta, agent_paths = ag_reg
        swarms = swarms or {}
        swarm_worker_of = {}
        for rcid, sw in swarms.items():
            for mname, minfo in (sw.get('members') or {}).items():
                mcid = minfo.get('cid')
                if mcid and mcid != rcid:
                    swarm_worker_of[mcid] = (rcid, mname, minfo)
        gemini_by_id = {f['cli']: f for f in gemini_files}
        gemini_ctxs = {f['cli']: load_json_dict(f['ctx']) for f in gemini_files}
        gemini_roots = []
        get_gparent = lambda cur: (
            (gemini_meta.get(cur) or {}).get('parent_conversation_id')
            or (gemini_ctxs.get(cur) or {}).get('parent')
            or (swarm_worker_of.get(cur) or ('',))[0]
        )
        for f in gemini_files:
            cid = f['cli']
            anc = _resolve_ancestor(cid, get_gparent, gemini_by_id)
            if anc:
                agents[cid] = f
                agent_files_by_id[cid].append(f)
                agents_of[anc].append(f)
                m = gemini_meta.get(cid) or {}
                fctx = gemini_ctxs.get(cid) or {}
                sw_hit = swarm_worker_of.get(cid)
                sw_name = sw_hit[1] if sw_hit else ''
                sw_info = sw_hit[2] if sw_hit else {}
                raw_an = (m.get('agent_name') or fctx.get('subagent_type') or '').strip()
                raw_tt = (m.get('title') or '').strip()
                raw_pv = re.sub(r'\s+', ' ', str(m.get('preview') or '')).strip()[:40]
                if sw_name:
                    lbl = sw_name
                elif raw_an == 'self':
                    if raw_tt and raw_tt.lower() != 'self' and not raw_tt.lower().startswith('subagent '):
                        lbl = raw_tt
                    elif raw_pv:
                        lbl = raw_pv
                    else:
                        lbl = raw_an
                else:
                    lbl = raw_an or raw_tt or raw_pv
                if lbl:
                    agent_labels[cid] = lbl
                    agent_paths[anc].setdefault('name:' + lbl.lower(), cid)
                is_cli = (m.get('source') == 'CORTEX_TRAJECTORY_SOURCE_CLI'
                          or '/antigravity-cli/' in f['path'].replace('\\', '/').lower())
                if m.get('killed') or sw_info.get('state') == 'killed':
                    g_state = 'killed'
                elif m.get('status') == 'CASCADE_RUN_STATUS_RUNNING' or sw_info.get('state') == 'running':
                    g_state = 'running'
                elif sw_info.get('state') == 'waiting':
                    g_state = 'waiting'
                else:
                    g_state = ''
                raw_p = get_gparent(cid)
                agent_meta[cid] = {
                    'model': fctx.get('model') or sw_info.get('model') or '',
                    'effort': fctx.get('effort') or sw_info.get('effort') or '',
                    'state': g_state,
                    'role': sw_info.get('role') or (m.get('agent_name') or fctx.get('subagent_type') or '').strip(),
                    'path': '',
                    'parent': raw_p if (raw_p and raw_p != anc and raw_p in gemini_by_id) else '',
                    'is_swarm': bool(sw_hit),
                    'swarm_name': sw_name,
                    'origin': 'antigravity-cli' if is_cli else 'antigravity',
                    'version': '',
                    'ts': m.get('last_modified_time') or fctx.get('ts') or '',
                }
            else:
                gemini_roots.append(f)
        for f in gemini_roots:
            cid = f['cli']
            ag_list = agents_of.get(cid, [])
            if f['id'] not in nonempty and not any(a['id'] in nonempty for a in ag_list):
                continue
            ctx = gemini_ctxs.get(cid) or {}
            m = gemini_meta.get(cid) or {}
            cwd = ''
            ws = m.get('workspace_uris') or ''
            if ws:
                try:
                    uris = json.loads(ws) if isinstance(ws, str) else ws
                except ValueError:
                    uris = [ws]
                if isinstance(uris, list) and uris:
                    cwd = gemini_mod.uri_to_path(uris[0])
            pid = m.get('project_id') or ''
            gp = gemini_projs.get(pid) or {}
            if not cwd and gp.get('cwd'):
                cwd = gemini_mod.uri_to_path(gp['cwd'])
            cwd = cwd or f['cwd'] or ''
            proj = project(cwd) if cwd else (gp.get('name') if gp.get('name') and pid != 'default-cli-project' else '无文件夹')
            is_cli = (m.get('source') == 'CORTEX_TRAJECTORY_SOURCE_CLI'
                      or '/antigravity-cli/' in f['path'].replace('\\', '/').lower())
            origin = 'antigravity-cli' if is_cli else 'antigravity'
            g_title = (m.get('title') or '').strip() or None
            g_status = ({'status_category': 'in_progress', 'status_detail': '', 'needs_action': ''}
                        if m.get('status') == 'CASCADE_RUN_STATUS_RUNNING' else None)
            ag_ids, ag_run = _agent_summary(ag_list, agent_meta)
            sw_obj = swarms.get(cid)
            sessions['gemini_' + cid] = Session(
                src='gemini', id='gemini_' + cid, page=page(cid.replace('-', '')),
                record_title=g_title, cwd=cwd, proj=proj, archived=bool(m.get('archived')),
                cli_ids=[cid], files=[f], size=f['size'], agent_files=ag_list, agent_ids=ag_ids, running_agents=ag_run,
                is_swarm=sw_obj is not None, swarm_title=(sw_obj.get('title') or '').strip() if sw_obj else '',
                model=ctx.get('model') or '', effort=ctx.get('effort') or '', origin=origin, status=g_status)

    def _build_accounts(self, sessions, emails, names):
        """会话属于哪个账号，账号叫什么。

        应用里的会话，看清单所在的子目录就知道账号。邮箱先看登录信息（emails）；没有的，
        看这个账号的会话记录里写着的邮箱，取出现最多的那个。终端里跑的会话没有清单，直接看记录里的邮箱。"""
        votes = collections.defaultdict(collections.Counter)
        for s in sessions:
            if s.src == 'claude' and s.account:
                for f in s.files:
                    if f['email']:
                        votes[s.account][f['email']] += 1
        email_of = {a: c.most_common(1)[0][0] for a, c in votes.items()}
        email_of.update(emails)
        other_accts = {s.account for s in sessions if s.src != 'claude' and s.account}
        by_email = {e.lower(): a for a, e in email_of.items() if not a.startswith('gemini:') and a not in other_accts}
        gemini_acct = next((k for k in emails if k.startswith('gemini:')), '')
        for s in sessions:
            if s.src == 'claude' and not s.account:
                e = next((f['email'] for f in reversed(s.files) if f['email']), '')
                s.account = by_email.get(e.lower(), e) if e else ''
            elif s.src == 'gemini' and not s.account and gemini_acct:
                s.account = gemini_acct
        accounts = {}
        for s in sessions:
            a = s.account
            if a and a not in accounts:
                email = email_of.get(a) or (a if '@' in a else '')
                accounts[a] = {'key': a, 'id': '' if ('@' in a or a.startswith('gemini:')) else a, 'email': email,
                               'src': s.src, 'profile': names.get(a, ''),
                               'name': email.split('@')[0] if email else names.get(a) or a[:8]}
        return accounts

    def account(self, s):
        return self._snap.accounts.get(s.account)

    def lineage(self, s, depth=0):
        base = self.lineage(s.parent, depth + 1) if s.parent and depth < 8 else []
        have = {f['id'] for f in base}
        return base + [f for f in s.files if f['id'] not in have]

    def signature(self, s, agents=True):
        """各份记录读到的位置。默认连子代理的记录也算：子代理在跑时，会话的用量跟着变（对话内容不变）。"""
        return tuple((f['id'], f['off']) for f in self.lineage(s) + (list(s.agent_files) if agents else []))

    def spend(self, s, by_file=None, sort=True):
        """这个会话自己花的用量，按真实时间排：各份记录和它调用的子代理里、由它自己的记录产生的回复。
        复刻会话里从原会话带来的那段（编号是原会话的）不算，那是原会话的花费。"""
        own = set(s.cli_ids) | {a['cli'] for a in s.agent_files if a['src'] in ('gemini', 'codex')}
        ag_fids = {a['id'] for a in s.agent_files}
        fids = [f['id'] for f in list(s.files) + list(s.agent_files)]
        if by_file is not None:
            seen, rows = set(), []
            for fid in fids:
                is_ag = fid in ag_fids
                for r in by_file.get(fid, ()):
                    if (is_ag or r['sid'] in own) and r['mid'] not in seen:
                        seen.add(r['mid'])
                        rows.append(r)
            if sort:
                rows.sort(key=lambda r: (ts_us(r['ts']), r['ts'] or ''))
            return rows
        rows = [r for r in self.index.usage(fids) if r['file'] in ag_fids or r['sid'] in own]
        if sort:
            rows.sort(key=lambda r: (ts_us(r['ts']), r['ts'] or ''))
        return rows

    def _title_of(self, s, first_prompt):
        return (s.record_title or s.file_title or first_prompt[:40] or '（无标题）').replace('\n', ' ')

    def _pack_summary(self, c):
        return {k: c[k] for k in SUMMARY_KEYS}

    def _ensure_disk_cache(self):
        with self._cache_lock:
            if self._disk_cache is None:
                self._disk_cache = self.index.load_sess_cache()
            return self._disk_cache

    def summary(self, s):
        """轻量会话摘要（列表、统计、搜索排序、父子标题使用），优先命中内存/SQLite 持久缓存，避免装配全量条目。"""
        isig, sig, psig = self.signature(s, agents=False), self.signature(s), pricing.signature()
        key = (isig, sig, psig)
        isig_s, sig_s = repr(isig), repr(sig)
        with self._cache_lock:
            hit = self._summaries.get(s.id)
            if hit and hit[0] == key:
                return dict(hit[1], title=self._title_of(s, hit[1]['first_prompt']))
            full = self._content.get(s.id)
            if full and full['isig'] == isig and full['sig'] == sig and full.get('psig') == psig:
                base = self._pack_summary(full)
                self._summaries[s.id] = (key, base)
                return dict(base, title=self._title_of(s, base['first_prompt']))
            dc = self._ensure_disk_cache()
            row = dc.get(s.id)
        if row and row[0] == isig_s and row[1] == sig_s and row[2] == psig:
            try:
                base = json.loads(row[3])
                with self._cache_lock:
                    self._summaries[s.id] = (key, base)
                return dict(base, title=self._title_of(s, base['first_prompt']))
            except ValueError:
                pass
        c = self.content(s)
        base = self._pack_summary(c)
        blob = json.dumps(base, ensure_ascii=False, separators=(',', ':'))
        with self._cache_lock:
            self._summaries[s.id] = (key, base)
            self._ensure_disk_cache()[s.id] = (isig_s, sig_s, psig, blob)
        self.index.save_sess_cache([(s.id, isig_s, sig_s, psig, blob)])
        return dict(base, title=c['title'])

    def summaries(self, sessions=None):
        """批量获取会话摘要：全冷启动时一次查完 usage 表并批量写回 SQLite 缓存，大幅降低首次加载耗时。"""
        snap = self._snap
        full_call = sessions is None or sessions is snap.sessions
        target_sessions = snap.sessions if sessions is None else list(sessions)
        psig = pricing.signature()
        out, missed = {}, []
        with self._cache_lock:
            dc = self._ensure_disk_cache()
            for s in target_sessions:
                isig, sig = self.signature(s, agents=False), self.signature(s)
                key = (isig, sig, psig)
                hit = self._summaries.get(s.id)
                if hit and hit[0] == key:
                    out[s.id] = dict(hit[1], title=self._title_of(s, hit[1]['first_prompt']))
                    continue
                isig_s, sig_s = repr(isig), repr(sig)
                row = dc.get(s.id)
                if row and row[0] == isig_s and row[1] == sig_s and row[2] == psig:
                    try:
                        base = json.loads(row[3])
                        self._summaries[s.id] = (key, base)
                        out[s.id] = dict(base, title=self._title_of(s, base['first_prompt']))
                        continue
                    except ValueError:
                        pass
                missed.append((s, isig, sig, isig_s, sig_s, key))
        if missed:
            # 缺失多项时一次性查完整个 usage 表（按 file, mid 去重，避免跨会话复刻同 mid 互相挤掉）
            by_file = None
            if len(missed) >= 4:
                by_file = collections.defaultdict(list)
                for r in self.index.usage_by_file():
                    by_file[r['file']].append(r)
            computed, to_save = [], []
            for s, isig, sig, isig_s, sig_s, key in missed:
                st = self._assemble_stats(s, snap, extras=False)
                st['usage'] = summary(self.spend(s, by_file, sort=False))
                base = self._pack_summary(st)
                out[s.id] = dict(base, title=self._title_of(s, base['first_prompt']))
                blob = json.dumps(base, ensure_ascii=False, separators=(',', ':'))
                computed.append((s.id, key, base, isig_s, sig_s, blob))
                to_save.append((s.id, isig_s, sig_s, psig, blob))
            with self._cache_lock:
                dc = self._ensure_disk_cache()
                for sid, key, base, isig_s, sig_s, blob in computed:
                    self._summaries[sid] = (key, base)
                    dc[sid] = (isig_s, sig_s, psig, blob)
            keep = {s.id for s in snap.sessions} if full_call else None
            self.index.save_sess_cache(to_save, keep_ids=keep)
        return out

    def usage_snapshot(self):
        """统计页专用的预聚合用量快照：把数万条逐次回复压缩为具名 UsageBucket 与 DayHours，
        并按当前快照版本与价目表缓存，切换时间/来源/账号时耗时从百毫秒级降到毫秒级。"""
        snap = self._snap
        key = (snap.ver, pricing.signature())
        with self._cache_lock:
            if self._usage_snap and self._usage_snap[0] == key:
                return self._usage_snap[1]
        rows = self.index.usage_stats()
        by_cli_get = snap.by_cli.get
        owner_get = snap.owner.get
        ag_owner_get = snap.agent_file_owner.get
        parts_fn = pricing.parts
        local_fn = local_time
        min_cache = {}
        bmap, hmap = {}, {}
        for fid, _mid, ts, sid, model, effort, speed, inp, out, cr, cw5, cw1h, web, think, _k in rows:
            s = (by_cli_get(sid) if sid else None) or owner_get(fid) or ag_owner_get(fid)
            if not s:
                continue
            cw = cw5 + cw1h
            p = parts_fn(model, speed, inp, out, cr, cw5, cw1h, web)
            if ts and len(ts) >= 17 and ts[-1] == 'Z' and ts[10] == 'T' and ts[13] == ':':
                mk = ts[:16]
                hm = min_cache.get(mk)
                if hm is None:
                    t = local_fn(mk + ':00Z')
                    hm = (t.date(), t.weekday(), t.hour) if t else (None, 0, 0)
                    min_cache[mk] = hm
                d, wd, hr = hm
            else:
                t = local_fn(ts)
                if t:
                    d, wd, hr = t.date(), t.weekday(), t.hour
                else:
                    d, wd, hr = None, 0, 0
            tok = inp + out + cr + cw
            if p:
                p0, p1, p2, p3, p4 = p
                cost = p0 + p1 + p2 + p3 + p4
                unp = 0
            else:
                p0 = p1 = p2 = p3 = p4 = cost = 0.0
                unp = 1 if tok else 0
            bk = (s.id, d, model, effort)
            b = bmap.get(bk)
            if b is None:
                bmap[bk] = UsageBucket(s, d, model, effort, inp, out, cr, cw, web, think, unp, p0, p1, p2, p3, p4, cost, tok)
            else:
                b.n += 1
                b.inp += inp
                b.out += out
                b.cr += cr
                b.cw += cw
                b.web += web
                b.think += think
                b.unpriced += unp
                b.p0 += p0
                b.p1 += p1
                b.p2 += p2
                b.p3 += p3
                b.p4 += p4
                b.cost += cost
                b.tokens += tok
            if d is not None:
                hk = (s.id, d)
                h = hmap.get(hk)
                if h is None:
                    hrs = [0] * 24
                    hrs[hr] = 1
                    hmap[hk] = (s, d, wd, hrs)
                else:
                    h[3][hr] += 1
        buckets = tuple(bmap.values())
        day_hours = tuple(DayHours(s, d, wd, tuple((hr, cnt) for hr, cnt in enumerate(hrs) if cnt))
                          for s, d, wd, hrs in hmap.values())
        res = (buckets, day_hours)
        with self._cache_lock:
            if self._snap.ver == snap.ver:
                self._usage_snap = (key, res)
        return res

    def claude_quota_summary(self):
        """缓存解析好的 Claude 额度快照 (latest, all_pts)，源文件未变时零重复扫描。"""
        raw = self.sources.plan_usage()
        with self._cache_lock:
            if self._claude_quota_cache and self._claude_quota_cache[0] is raw:
                return self._claude_quota_cache[1]
        latest, all_pts = {}, collections.defaultdict(list)
        for org, t, fh, sd in raw:
            if fh is None and sd is None:
                continue
            latest[org] = (t, fh, sd)
            val = sd if isinstance(sd, (int, float)) else fh
            if isinstance(val, (int, float)):
                all_pts[org].append((t, val))
        res = (latest, dict(all_pts))
        with self._cache_lock:
            self._claude_quota_cache = (raw, res)
        return res

    def codex_quota_summary(self):
        """缓存解析好的 Codex 额度快照 (latest, all_pts)，目录版本未变时零 SQL 与零时间/JSON 重复解析。"""
        snap = self._snap
        with self._cache_lock:
            if self._quota_cache and self._quota_cache[0] == snap.ver:
                return self._quota_cache[1]
        latest_x, all_pts_x = {}, collections.defaultdict(list)
        owner_get, ag_owner_get = snap.owner.get, snap.agent_file_owner.get
        local_fn = local_time
        for r in self.index.quotas('codex'):
            fh, sd = r['fh'], r['sd']
            if fh is None and sd is None:
                continue
            dt = local_fn(r['ts'])
            if not dt:
                continue
            ms = int(dt.timestamp() * 1000)
            owner = owner_get(r['file']) or ag_owner_get(r['file'])
            key = r['acct'] or (owner.account if owner else '') or 'codex'
            ex = {}
            raw_ex = r['extra']
            if raw_ex:
                try:
                    ex = json.loads(raw_ex)
                except ValueError:
                    ex = {}
            prev = latest_x.get(key)
            if not prev or ms >= prev[0]:
                # 仅在 1 小时内合并拆分上报的 5h/7d 字段，避免把几天前的旧 5h 窗口带到最新快照里
                near = bool(prev and ms - prev[0] <= 3600_000)
                pex = prev[3] if near else {}
                merged_ex = dict(pex, **ex) if ex else (dict(pex) if pex else {})
                latest_x[key] = (ms, fh if fh is not None else (prev[1] if near else None),
                                 sd if sd is not None else (prev[2] if near else None), merged_ex)
            val = sd if isinstance(sd, (int, float)) else fh
            if isinstance(val, (int, float)):
                all_pts_x[key].append((ms, val))
        res = (latest_x, dict(all_pts_x))
        with self._cache_lock:
            if self._snap.ver == snap.ver:
                self._quota_cache = (snap.ver, res)
        return res

    def merged(self, s, depth=0):
        """(记录, 父子关系)：父会话里更早的部分 + 自己的各份记录，去重后按真实时间（或分段主干/旧分支序）排序。

        记录文件只会追加：自己的各份记录只是变长了的话，只读新增的那些行，接在上次的结果后面；
        以 64 位紧凑摘要替代原文字符串驻留，单文件线性无父会话直接跳过哈希去重。"""
        sig = self.signature(s, agents=False)
        is_codex = s.src == 'codex'
        is_linear = s.src in ('codex', 'gemini')
        cutoffs = _segment_cutoffs(s.files) if is_codex else None
        fast_single = is_linear and len(s.files) == 1 and not s.parent
        with self._cache_lock:
            hit = self._merged.get_lru(s.id)
            if hit and hit['sig'] == sig:
                return hit['out'], hit['links']
            read = {f['id']: f['off'] for f in s.files}
            grown = bool(hit and hit['read'].keys() == read.keys()
                         and hit.get('cutoffs') == cutoffs
                         and all(read[k] >= v for k, v in hit['read'].items()))
            if grown:
                out, links = list(hit['out']), dict(hit['links'])
                seen_u = set(hit['seen_u']) if hit['seen_u'] is not None else None
                seen_c = set(hit['seen_c']) if hit['seen_c'] is not None else None
                prev_read = dict(hit['read'])
        if fast_single:
            if grown:
                new = self._records(s.files, links, prev_read, cutoffs=cutoffs, segmented=is_codex, need_hash=False)
            else:
                links = {}
                out = []
                new = self._records(s.files, links, cutoffs=cutoffs, segmented=is_codex, need_hash=False)
            prev_key = (out[-1].get('seg_ord', 0), ts_us(out[-1]['ts'])) if out else (-2, -1)
            need_sort = False
            for r in new:
                cur_key = (r.get('seg_ord', 0), ts_us(r['ts']))
                if not need_sort and cur_key < prev_key:
                    need_sort = True
                prev_key = cur_key
                out.append(r)
            if need_sort:
                out.sort(key=lambda r: (r.get('seg_ord', 0), ts_us(r['ts'])))
            with self._cache_lock:
                self._merged.put_lru(s.id, {'sig': sig, 'read': read, 'cutoffs': cutoffs, 'out': out,
                                            'links': links, 'seen_u': None, 'seen_c': None})
            return out, links

        if grown:
            if seen_u is None:
                seen_u = {r['uuid'] for r in out if r['uuid']}
            if seen_c is None:
                seen_c = {(r['kind'], r['ts'], r.get('_h')) for r in out}
            new = self._records(s.files, links, prev_read, cutoffs=cutoffs, segmented=is_codex)
        else:
            links = {}
            own = self._records(s.files, links, cutoffs=cutoffs, segmented=is_codex)
            base = []
            if s.parent and depth < 8:
                precs, plinks = self.merged(s.parent, depth + 1)
                p_clean = [r for r in precs if not r.get('seg_branch')]
                fork_cut = None
                if is_codex and s.files and len(s.parent.files) == 1:
                    hb0 = load_json_dict(s.files[0].get('ctx')).get('history_base')
                    if isinstance(hb0, dict) and hb0.get('thread_id') in s.parent.cli_ids:
                        rc = hb0.get('end_byte_offset')
                        plim = s.parent.files[0]['off'] or s.parent.files[0]['size'] or 0
                        if isinstance(rc, int) and not isinstance(rc, bool) and 0 <= rc <= plim:
                            fork_cut = rc
                if fork_cut is not None:
                    base = [dict(r, h=r.get('_h'), seg_ord=-1) for r in p_clean if r['off'] < fork_cut]
                else:
                    first_us = min((ts_us(r['ts']) for r in own if ts_us(r['ts']) >= 0), default=-1)
                    if first_us >= 0:
                        base = [dict(r, h=r.get('_h'), seg_ord=-1) for r in p_clean if 0 <= ts_us(r['ts']) < first_us]
                for u, p in plinks.items():
                    links.setdefault(u, p)
            out, seen_u, seen_c, new = [], set(), set(), base + own
        prev_key = (out[-1].get('seg_ord', 0), ts_us(out[-1]['ts'])) if out else (-2, -1)
        need_sort = not grown
        for r in new:
            digest = r.pop('h', None) or r.get('_h')
            if digest is None:
                raw_s = json.dumps(r['d'], ensure_ascii=False, separators=(',', ':'))
                digest = (len(raw_s), hash(raw_s))
            key = (r['kind'], r['ts'], digest)
            if (r['uuid'] and r['uuid'] in seen_u) or key in seen_c:
                continue
            if r['uuid']:
                seen_u.add(r['uuid'])
            seen_c.add(key)
            r['_h'] = digest
            links.setdefault(r['uuid'], r['parent'])
            cur_key = (r.get('seg_ord', 0), ts_us(r['ts']))
            if not need_sort and cur_key < prev_key:
                need_sort = True
            prev_key = cur_key
            out.append(r)
        if need_sort:
            out.sort(key=lambda r: (r.get('seg_ord', 0), ts_us(r['ts'])))
        with self._cache_lock:
            self._merged.put_lru(s.id, {'sig': sig, 'read': read, 'cutoffs': cutoffs, 'out': out,
                                        'links': links, 'seen_u': seen_u, 'seen_c': seen_c})
        return out, links

    def _records(self, files, links, since=None, cutoffs=None, segmented=False, need_hash=True):
        """各份记录里（since：{文件: 位置} 之后新增的）的记录；只起连接作用的行记进 links。"""
        out = []
        json_loads = json.loads
        for idx, f in enumerate(files):
            fid = f['id']
            cut = cutoffs.get(fid) if cutoffs else None
            for row in self.index.rows(fid, (since or {}).get(fid, 0)):
                if row['kind'] == 'link':
                    if need_hash:
                        links.setdefault(row['uuid'], row['parent'])
                else:
                    raw = row['data'] or ''
                    is_br = cut is not None and row['off'] >= cut
                    rec = {'file': row['file'], 'off': row['off'], 'uuid': row['uuid'], 'parent': row['parent'],
                           'ts': row['ts'] or '', 'sid': row['sid'], 'kind': row['kind'],
                           'd': json_loads(raw)}
                    if need_hash:
                        rec['h'] = (len(raw), hash(raw))
                    if is_br:
                        rec['seg_branch'] = 'seg_%d' % fid
                    if segmented:
                        rec['seg_ord'] = idx * 2 + (1 if is_br else 0)
                    out.append(rec)
        return out

    def _path_map(self, s, snap=None):
        if not s:
            return {}
        snap = snap or self._snap
        out = {}
        for cli in s.cli_ids:
            m = snap.agent_paths.get(cli)
            if m:
                out.update(m)
        return out

    def _agent_resolver(self, s, snap=None):
        pmap = self._path_map(s, snap)
        if not pmap:
            return lambda raw: None if isinstance(raw, str) and raw.startswith(('path:', 'name:')) else raw

        def resolve(raw):
            if not isinstance(raw, str) or not raw:
                return None
            if raw.startswith('path:'):
                p = raw[5:].strip().lower()
                return pmap.get(p) or pmap.get(p.rsplit('/', 1)[-1])
            if raw.startswith('name:'):
                n = raw[5:].strip().lower()
                return pmap.get('name:' + n) or pmap.get(n)
            return raw

        return resolve

    def _subagent_row(self, aid, snap=None, cost=0.0, parent='', is_swarm=False):
        snap = snap or self._snap
        am = snap.agent_meta.get(aid) or {}
        name = snap.agent_labels.get(aid) or aid[:8]
        row = {'id': aid, 'name': name}
        if am.get('model'):
            row['model'] = pricing.model_name(am['model']) or am['model']
        if am.get('state'):
            row['state'] = am['state']
        role = am.get('role') or ''
        if role and role != name:
            row['role'] = role
        if cost and cost > 0:
            row['cost'] = round(cost, 6)
        if parent:
            row['parent'] = parent
        if is_swarm or am.get('is_swarm'):
            row['is_swarm'] = True
        return row

    def _agent_costs_and_fast_parents(self, s, ag_ids, sw, snap):
        """轻量计算子代理花费与派生父指针（单条 usage SQL + 内存元数据，绝不触发子代理对话装配）。"""
        ag_set = set(ag_ids)
        fid_to_aid = {}
        for aid in ag_ids:
            for af in (snap.agent_files_by_id.get(aid) or ([snap.agents[aid]] if aid in snap.agents else ())):
                fid_to_aid[af['id']] = aid
        cost_by_aid = collections.defaultdict(float)
        if fid_to_aid:
            for r in self.index.usage(list(fid_to_aid)):
                aid = fid_to_aid.get(r['file'])
                if aid:
                    cost_by_aid[aid] += sum(pricing.row_parts(r) or ())
        parent_aid = {}
        for aid in ag_ids:
            p = (snap.agent_meta.get(aid) or {}).get('parent') or ''
            if p in ag_set and p != aid:
                parent_aid[aid] = p
        if sw and sw.get('board'):
            mid_to_aid = {}
            for mname, minfo in (sw.get('members') or {}).items():
                mcid = minfo.get('cid') or ''
                if mname != 'coordinator' and mcid in ag_set:
                    mid_to_aid[mname] = mcid
            for b in sw['board']:
                if b.get('kind') != 'brief':
                    continue
                sender = b.get('agent') or ''
                p_aid = mid_to_aid.get(sender)
                if not p_aid:
                    continue
                for mt in dict.fromkeys(MENTION_RE.findall(b.get('text') or '')):
                    c_aid = mid_to_aid.get(mt)
                    if c_aid and c_aid != p_aid and c_aid not in parent_aid:
                        parent_aid[c_aid] = p_aid
        return dict(cost_by_aid), parent_aid

    def _agent_first_readable_prompt(self, aid, snap):
        """当 Codex spawn_agent 入参被加密时，按需只读该子代理前几行提取可读首条指令。"""
        afs = snap.agent_files_by_id.get(aid) or ([snap.agents[aid]] if aid in snap.agents else ())
        if not afs:
            return ''
        prov = providers.get(afs[0]['src'])
        rows = self.index.con().execute(
            "SELECT data FROM rec WHERE file=? AND kind='user' ORDER BY off LIMIT 5", (afs[0]['id'],)
        ).fetchall()
        for r in rows:
            d = load_json_dict(r['data'])
            if d.get('meta') or d.get('compact') or d.get('origin') in ('task-notification', 'peer'):
                continue
            blks = d.get('b') or ()
            if any(b[0] == 'res' for b in blks):
                continue
            txt = prov.clean_prompt('\n\n'.join(b[1] for b in blks if b[0] == 'text'))
            cleaned = trim_peer_text(txt, 1200)
            if cleaned and not INTERRUPT.fullmatch(cleaned) and not cleaned.startswith(NOTE_PREFIX):
                return cleaned
        return ''

    def _collab_bundle(self, s, snap=None):
        """统一构建并缓存会话的多代理/Swarm 协作图谱：由 SQLite C 层预筛的 collab_events 驱动，无需装配全部子代理对话。"""
        snap = snap or self._snap
        cur_cli = s.cli_ids[-1] if s.cli_ids else ''
        sw = snap.swarms.get(cur_cli) if s.src == 'gemini' and cur_cli else None
        ag_ids = list(s.agent_ids or dict.fromkeys(re.sub(r'^agent-', '', a['cli']) for a in s.agent_files))
        if not sw and not ag_ids:
            return None
        sw_sig = (sw['title'], sw['board_n'], tuple((k, v['state'], v['model']) for k, v in sw['members'].items())) if sw else None
        sig_key = (snap.ver, self.signature(s), pricing.signature(), sw_sig)
        with self._cache_lock:
            hit = self._collab.get_lru(s.id)
        if hit and hit[0] == sig_key:
            return hit[1]

        ag_set = set(ag_ids)
        cost_by_aid, parent_aid = self._agent_costs_and_fast_parents(s, ag_ids, sw, snap)
        own_sids = set(s.cli_ids)
        root_fids = [f['id'] for f in s.files]
        root_cost = sum(sum(pricing.row_parts(r) or ()) for r in self.index.usage(root_fids) if r['sid'] in own_sids) if root_fids else 0.0

        pmap = self._path_map(s, snap)
        resolve_fn = self._agent_resolver(s, snap)

        def norm_agents(raw):
            out = []
            for x in raw:
                if not isinstance(x, str) or not x:
                    continue
                v = resolve_fn(x)
                if v and v not in out:
                    out.append(v)
            return out

        def resolve_ep(raw):
            if not isinstance(raw, str) or not raw.strip():
                return None
            ep = raw.strip()
            if ep == '/root':
                return ''
            low = ep.lower()
            if low in ag_set:
                return low
            if ep in ag_set:
                return ep
            return pmap.get(low) or pmap.get('name:' + low) or pmap.get(low.rsplit('/', 1)[-1])

        def creates_cycle(child, cand_parent):
            cur = cand_parent
            seen = {child}
            while cur:
                if cur in seen:
                    return True
                seen.add(cur)
                cur = parent_aid.get(cur, '')
            return False

        # 单次 SQL 扫描主会话与全部子代理文件里的派生/对等通信事件（自动剔除分段回退尾支与重启重复块）
        fid_actor = {}
        fid_cutoffs = {}
        if s.files:
            for f in s.files:
                fid_actor[f['id']] = ''
            if s.src == 'codex':
                fid_cutoffs.update(_segment_cutoffs(s.files))
        for aid in ag_ids:
            afs = snap.agent_files_by_id.get(aid) or ([snap.agents[aid]] if aid in snap.agents else ())
            for af in afs:
                fid_actor[af['id']] = aid
            if afs and afs[0]['src'] == 'codex':
                fid_cutoffs.update(_segment_cutoffs(afs))

        def enc_placeholder(mt):
            if mt == 'NEW_TASK':
                return '（Codex 已加密该条任务指派正文 · 本地仅保留路由与时间）'
            return '（Codex 已加密该条代理消息正文 · 本地仅保留路由与时间）'

        calls_by_key = {}
        ordered_calls = []
        seen_notes = set()
        incoming_plain = []
        incoming_cipher = []
        json_loads = json.loads
        for row in self.index.collab_events(list(fid_actor)):
            fid = row['file']
            cut = fid_cutoffs.get(fid)
            if cut is not None and row['off'] >= cut:
                continue
            actor_aid = fid_actor[fid]
            d = json_loads(row['data'] or '{}')
            if d.get('meta'):
                continue
            rk, rts = row['kind'], row['ts'] or ''
            if rk == 'assistant':
                for blk in d.get('b') or ():
                    if blk[0] != 'use':
                        continue
                    cid = blk[1]
                    extra = blk[5] or {}
                    rel = extra.get('rel') or ''
                    if cid and (actor_aid, cid) in calls_by_key:
                        continue
                    raw_use = list(extra.get('agent_refs') or ())
                    if extra.get('agent_ref'):
                        raw_use.insert(0, extra['agent_ref'])
                    entry = {
                        'actor': actor_aid, 'ts': rts, 'rel': rel, 'hint': blk[3] or '',
                        'agents': norm_agents(raw_use),
                        'peer_to': extra.get('peer_to') or '',
                        'peer_msg': extra.get('peer_msg') or '',
                        'cipher': bool(extra.get('cipher')),
                        'msg_type': extra.get('msg_type') or '',
                    }
                    if cid:
                        calls_by_key[(actor_aid, cid)] = entry
                    ordered_calls.append(entry)
            elif rk == 'user':
                for blk in d.get('b') or ():
                    if blk[0] == 'res':
                        tu = calls_by_key.get((actor_aid, blk[1]))
                        if tu is not None:
                            raw_res = list(blk[9]) if len(blk) > 9 and isinstance(blk[9], list) else ([blk[8]] if blk[8] else [])
                            res_ags = norm_agents(raw_res)
                            for x in res_ags:
                                if x not in tu['agents']:
                                    tu['agents'].append(x)
                            if res_ags and not tu['rel']:
                                tu['rel'] = 'spawn'
                if d.get('origin') == 'peer':
                    is_ciph = bool(d.get('cipher'))
                    mtype = d.get('msg_type') or ''
                    pmsg = '' if is_ciph else trim_peer_text(d.get('peer_msg') or '')
                    if not is_ciph and not pmsg:
                        raw_txt = '\n\n'.join(b[1] for b in (d.get('b') or ()) if b[0] == 'text')
                        pmsg = trim_peer_text(raw_txt)
                    if not pmsg and not is_ciph:
                        continue
                    nkey = (actor_aid, row['off'], rts, mtype, pmsg)
                    if nkey not in seen_notes:
                        seen_notes.add(nkey)
                        src_ep = resolve_ep(d.get('peer_from') or '')
                        dst_ep = resolve_ep(d.get('peer_to') or '')
                        if dst_ep is None:
                            dst_ep = actor_aid
                        if src_ep is None:
                            note_ags = norm_agents(d.get('agents') or ())
                            cands = [x for x in note_ags if x in ag_set and x != dst_ep]
                            if len(cands) == 1:
                                src_ep = cands[0]
                        if src_ep is not None and src_ep != dst_ep:
                            if is_ciph:
                                incoming_cipher.append((rts, src_ep, dst_ep, mtype))
                            else:
                                incoming_plain.append((rts, src_ep, dst_ep, pmsg, mtype))

        raw_spawn_msgs = []
        plain_out = collections.defaultdict(list)
        cipher_out = collections.defaultdict(list)
        plain_in = collections.defaultdict(list)
        cipher_in = collections.defaultdict(list)
        spawn_cipher_cnt = collections.Counter()

        for ts_v, src_ep, dst_ep, pmsg, mtype in incoming_plain:
            plain_in[(src_ep, dst_ep)].append((ts_v, pmsg, mtype))
        for ts_v, src_ep, dst_ep, mtype in incoming_cipher:
            cipher_in[(src_ep, dst_ep)].append((ts_v, mtype))

        for tu in ordered_calls:
            rel = tu['rel']
            actor_aid = tu['actor']
            if rel == 'spawn':
                targets = [x for x in tu['agents'] if x in ag_set and x != actor_aid]
                for tgt in targets:
                    if actor_aid and tgt not in parent_aid and not creates_cycle(tgt, actor_aid):
                        parent_aid[tgt] = actor_aid
                    if tu['cipher']:
                        spawn_cipher_cnt[(actor_aid, tgt)] += 1
                if targets:
                    s_txt = tu['peer_msg']
                    if not s_txt and len(targets) == 1 and not (sw and sw.get('board')):
                        s_txt = self._agent_first_readable_prompt(targets[0], snap)
                    if not s_txt and not tu['cipher'] and tu['hint'] and not is_opaque_cipher(tu['hint']):
                        s_txt = tu['hint']
                    if s_txt:
                        raw_spawn_msgs.append((tu['ts'], actor_aid, targets, s_txt, False, tu['msg_type']))
                    elif tu['cipher']:
                        mt = tu['msg_type'] or 'NEW_TASK'
                        raw_spawn_msgs.append((tu['ts'], actor_aid, targets, enc_placeholder(mt), True, mt))
            elif rel == 'peer':
                targets = [x for x in tu['agents'] if x in ag_set and x != actor_aid]
                if not targets and tu['peer_to']:
                    ep = resolve_ep(tu['peer_to'])
                    if ep is not None and ep != actor_aid:
                        targets = [ep]
                for tgt in targets:
                    pair = (actor_aid, tgt)
                    if tu['peer_msg'] and not tu['cipher']:
                        plain_out[pair].append((tu['ts'], tu['peer_msg'], tu['msg_type']))
                    else:
                        h_clean = '' if is_opaque_cipher(tu['hint']) else tu['hint']
                        cipher_out[pair].append((tu['ts'], h_clean, tu['cipher'], tu['msg_type']))

        # 明文/加密对账合并：
        # 1) FINAL_ANSWER 始终作为独立明文回报输出（不冲抵同方向 send_message）；
        # 2) 直发明文消息优先取更多的一侧；
        # 3) 接收端加密信封（MESSAGE/NEW_TASK）先扣除对应 spawn_agent 产生的首条 NEW_TASK，再与发送端密文一对一去重合并
        raw_peer_msgs = []
        all_pairs = dict.fromkeys(list(plain_out) + list(plain_in) + list(cipher_out) + list(cipher_in))
        for pair in all_pairs:
            src_aid, dst_aid = pair
            p_out = plain_out.get(pair, ())
            p_in_all = plain_in.get(pair, ())
            c_out = cipher_out.get(pair, ())
            c_in_all = cipher_in.get(pair, ())

            p_in_final = [x for x in p_in_all if x[2] == 'FINAL_ANSWER']
            p_in_msg = [x for x in p_in_all if x[2] != 'FINAL_ANSWER']

            if p_out and not c_out and not c_in_all:
                chosen = p_out if len(p_out) >= len(p_in_msg) else p_in_msg
                for ts_v, txt, mt in chosen:
                    raw_peer_msgs.append((ts_v, src_aid, [dst_aid], txt, False, mt))
                covered_by_plain = len(p_in_msg)
            else:
                for ts_v, txt, mt in p_in_msg:
                    raw_peer_msgs.append((ts_v, src_aid, [dst_aid], txt, False, mt))
                for ts_v, txt, mt in p_out:
                    raw_peer_msgs.append((ts_v, src_aid, [dst_aid], txt, False, mt))
                covered_by_plain = len(p_in_msg)

            sp_ciph_n = spawn_cipher_cnt.get(pair, 0)
            in_nt = sum(1 for _, mt in c_in_all if mt == 'NEW_TASK')
            out_nt = sum(1 for _, _, _, mt in c_out if mt == 'NEW_TASK')
            drop_nt = min(sp_ciph_n, max(0, in_nt - out_nt))
            c_in_peer = []
            for ts_v, mt in c_in_all:
                if drop_nt > 0 and mt == 'NEW_TASK':
                    drop_nt -= 1
                    continue
                c_in_peer.append((ts_v, mt))

            for ts_v, mt in c_in_peer:
                raw_peer_msgs.append((ts_v, src_aid, [dst_aid], enc_placeholder(mt), True, mt))
            for ts_v, h_clean, is_ciph, mt in c_out[len(c_in_peer) + covered_by_plain:]:
                if is_ciph:
                    raw_peer_msgs.append((ts_v, src_aid, [dst_aid], enc_placeholder(mt), True, mt))
                else:
                    raw_peer_msgs.append((ts_v, src_aid, [dst_aid], h_clean or '（代理通信）', False, mt))

            for ts_v, txt, mt in p_in_final:
                raw_peer_msgs.append((ts_v, src_aid, [dst_aid], txt, False, mt))

        is_swarm = bool(sw)
        members = []
        aid_to_mid = {'': 'coordinator' if is_swarm else 'root'}
        mid_to_aid = {}

        if is_swarm:
            sw_members = sw.get('members') or {}
            coord_info = sw_members.get('coordinator') or {}
            c_mod = coord_info.get('model') or s.model or ''
            c_state = 'running' if s.status.get('status_category') == 'in_progress' else (coord_info.get('state') or '')
            members.append({
                'id': 'coordinator', 'aid': '', 'name': 'coordinator', 'role': 'coordinator',
                'model': pricing.model_name(c_mod) if c_mod else '', 'state': c_state,
                'cost': round(root_cost, 6), 'is_root': True, 'parent': '',
            })
            seen_aids = set()
            for mname, minfo in sw_members.items():
                if mname == 'coordinator':
                    continue
                mcid = minfo.get('cid') or ''
                has_ag = mcid in ag_set
                if has_ag:
                    seen_aids.add(mcid)
                    aid_to_mid[mcid] = mname
                    mid_to_aid[mname] = mcid
                am = (snap.agent_meta.get(mcid) or {}) if has_ag else {}
                m_mod = am.get('model') or minfo.get('model') or ''
                m_st = 'killed' if minfo.get('state') == 'killed' else (am.get('state') or minfo.get('state') or '')
                members.append({
                    'id': mname, 'aid': mcid if has_ag else '', 'name': mname,
                    'role': minfo.get('role') or am.get('role') or 'worker',
                    'model': (pricing.model_name(m_mod) or m_mod) if m_mod else '',
                    'state': m_st, 'cost': round(cost_by_aid.get(mcid, 0.0), 6),
                    'is_root': False, 'parent': 'coordinator',
                })
            for aid in ag_ids:
                if aid in seen_aids:
                    continue
                aid_to_mid[aid] = aid
                mid_to_aid[aid] = aid
                am = snap.agent_meta.get(aid) or {}
                m_mod = am.get('model') or ''
                nm = snap.agent_labels.get(aid) or aid[:8]
                members.append({
                    'id': aid, 'aid': aid, 'name': nm, 'role': am.get('role') or '',
                    'model': (pricing.model_name(m_mod) or m_mod) if m_mod else '',
                    'state': am.get('state') or '', 'cost': round(cost_by_aid.get(aid, 0.0), 6),
                    'is_root': False, 'parent': 'coordinator',
                })
        else:
            r_state = 'running' if s.status.get('status_category') == 'in_progress' else ''
            members.append({
                'id': 'root', 'aid': '', 'name': '主会话', 'role': providers.get(s.src).name,
                'model': pricing.model_name(s.model) if s.model else '', 'state': r_state,
                'cost': round(root_cost, 6), 'is_root': True, 'parent': '',
            })
            for aid in ag_ids:
                aid_to_mid[aid] = aid
                mid_to_aid[aid] = aid
                am = snap.agent_meta.get(aid) or {}
                m_mod = am.get('model') or ''
                nm = snap.agent_labels.get(aid) or aid[:8]
                members.append({
                    'id': aid, 'aid': aid, 'name': nm, 'role': am.get('role') or '',
                    'model': (pricing.model_name(m_mod) or m_mod) if m_mod else '',
                    'state': am.get('state') or '', 'cost': round(cost_by_aid.get(aid, 0.0), 6),
                    'is_root': False, 'parent': 'root',
                })

        mem_by_id = {m['id']: m for m in members}
        root_mid = 'coordinator' if is_swarm else 'root'

        # 同步子代理派生父节点到 member.parent；Swarm board 的 brief 还会进一步精化 helper 的派生者
        for aid, p_aid in parent_aid.items():
            c_mid, p_mid = aid_to_mid.get(aid), aid_to_mid.get(p_aid)
            if c_mid in mem_by_id and p_mid in mem_by_id and c_mid != p_mid:
                mem_by_id[c_mid]['parent'] = p_mid

        peer_counts = collections.Counter()
        messages = []

        if is_swarm and sw.get('board'):
            known_mids = list(mem_by_id)
            for b in sw['board']:
                sender = b.get('agent') or root_mid
                txt = b.get('text') or ''
                raw_mentions = list(dict.fromkeys(MENTION_RE.findall(txt)))
                targets = []
                is_all = False
                for mt in raw_mentions:
                    if mt == 'all':
                        is_all = True
                    elif mt in mem_by_id and mt != sender:
                        if mt not in targets:
                            targets.append(mt)
                    else:
                        pref = mt + '-'
                        for km in known_mids:
                            if km != sender and km.startswith(pref) and km[len(pref):].isdigit() and km not in targets:
                                targets.append(km)
                is_brief = b.get('kind') == 'brief'
                if is_brief and targets:
                    for tgt in targets:
                        if sender in mem_by_id and sender != root_mid and mem_by_id[tgt]['parent'] == root_mid:
                            mem_by_id[tgt]['parent'] = sender
                            c_aid, p_aid = mid_to_aid.get(tgt), mid_to_aid.get(sender)
                            if c_aid and p_aid and c_aid not in parent_aid and not creates_cycle(c_aid, p_aid):
                                parent_aid[c_aid] = p_aid
                elif not is_brief:
                    edge_targets = targets or ([km for km in known_mids if km != sender] if is_all and len(known_mids) <= 6 else [])
                    for tgt in edge_targets:
                        if sender in mem_by_id and tgt in mem_by_id and sender != tgt:
                            peer_counts[(sender, tgt)] += 1
                shown_to = targets or (([km for km in known_mids if km != sender] if len(known_mids) <= 8 else ['all']) if is_all else [])
                messages.append({
                    'seq': b['seq'],
                    'from': sender,
                    'to': shown_to,
                    'kind': 'spawn' if is_brief else 'board',
                    'time': b.get('time') or '',
                    'text': txt,
                })

        # 补充非 Swarm（或 Swarm 之外通过 send_message 点对点发送）的通信与派生记录
        timed_events = []
        if not (is_swarm and sw.get('board')):
            for ts_v, src_aid, dst_aids, txt, is_enc, mtype in raw_spawn_msgs:
                s_mid = aid_to_mid.get(src_aid, root_mid)
                d_mids = [aid_to_mid[d] for d in dst_aids if d in aid_to_mid]
                if d_mids and txt:
                    timed_events.append((ts_us(ts_v), ts_v, s_mid, d_mids, 'spawn', txt, is_enc, mtype))
        for ts_v, src_aid, dst_aids, txt, is_enc, mtype in raw_peer_msgs:
            s_mid = aid_to_mid.get(src_aid, root_mid)
            d_mids = [aid_to_mid[d] for d in dst_aids if d in aid_to_mid and aid_to_mid[d] != s_mid]
            if d_mids:
                for dm in d_mids:
                    peer_counts[(s_mid, dm)] += 1
                timed_events.append((ts_us(ts_v), ts_v, s_mid, d_mids, 'peer', txt, is_enc, mtype))

        if timed_events:
            timed_events.sort(key=lambda x: (x[0], x[1]))
            base_seq = len(messages)
            for idx, (_us, ts_v, s_mid, d_mids, knd, txt, is_enc, mtype) in enumerate(timed_events, 1):
                item = {
                    'seq': base_seq + idx,
                    'from': s_mid,
                    'to': d_mids,
                    'kind': knd,
                    'time': _fmt_collab_time(ts_v),
                    'text': txt,
                }
                if is_enc:
                    item['enc'] = True
                if mtype:
                    item['msg_type'] = mtype
                messages.append(item)

        edges = []
        for m in members:
            if not m['is_root'] and m['parent'] and m['parent'] in mem_by_id:
                edges.append({'from': m['parent'], 'to': m['id'], 'kind': 'spawn', 'count': 1})
        for (src_m, dst_m), cnt in peer_counts.items():
            if cnt > 0 and src_m in mem_by_id and dst_m in mem_by_id and src_m != dst_m:
                edges.append({'from': src_m, 'to': dst_m, 'kind': 'peer', 'count': cnt})

        children_by_aid = collections.defaultdict(list)
        for aid in ag_ids:
            p = parent_aid.get(aid)
            if p and p in ag_set:
                children_by_aid[p].append(aid)

        peers_by_aid = collections.defaultdict(list)
        for aid in ag_ids:
            my_mid = aid_to_mid.get(aid)
            if not my_mid:
                continue
            partner_mids = []
            for (sm, dm) in peer_counts:
                other = dm if sm == my_mid else (sm if dm == my_mid else None)
                if other and other in mid_to_aid and other not in partner_mids:
                    partner_mids.append(other)
            for pm in partner_mids:
                p_aid = mid_to_aid[pm]
                sent_n = peer_counts.get((my_mid, pm), 0)
                recv_n = peer_counts.get((pm, my_mid), 0)
                if sent_n or recv_n:
                    prow = self._subagent_row(p_aid, snap, cost=cost_by_aid.get(p_aid, 0.0), is_swarm=is_swarm)
                    prow.update(sent=sent_n, recv=recv_n, total=sent_n + recv_n)
                    peers_by_aid[aid].append(prow)
            if peers_by_aid.get(aid):
                peers_by_aid[aid].sort(key=lambda p: (-p['total'], -p['sent'], (p.get('name') or '').lower(), p['id']))

        collab_title = (sw.get('title') if sw else '') or ''
        running_n = sum(1 for m in members if not m['is_root'] and m.get('state') == 'running')
        collab_payload = {
            'is_swarm': is_swarm,
            'title': collab_title,
            'goal': sw.get('goal') if sw else None,
            'threads': sw.get('threads') if sw else [],
            'members': members,
            'edges': edges,
            'messages': messages,
        }
        collab_summary = {
            'is_swarm': is_swarm,
            'title': collab_title,
            'members': len(members),
            'running': running_n,
            'edges': len(edges),
            'messages': len(messages),
        }
        bundle = {
            'collab': collab_payload,
            'summary': collab_summary,
            'cost_by_aid': dict(cost_by_aid),
            'parent_aid': parent_aid,
            'children_by_aid': dict(children_by_aid),
            'peers_by_aid': dict(peers_by_aid),
            'is_swarm': is_swarm,
        }
        with self._cache_lock:
            self._collab.put_lru(s.id, (sig_key, bundle))
        return bundle

    def collab(self, s):
        """会话完整协作拓扑、线程与留言板数据（供 GET /api/collab 与离线导出内嵌 #collab 使用）。"""
        b = self._collab_bundle(s)
        if b:
            return b['collab']
        return {'is_swarm': False, 'title': '', 'goal': None, 'threads': [], 'members': [], 'edges': [], 'messages': []}

    def _assemble_stats(self, s, snap=None, extras=True):
        prov = providers.get(s.src)
        recs, links = self.merged(s)
        items = assemble(recs, links, set(s.cli_ids), bool(s.parent), has_branches=prov.has_branches,
                         resolve_agent=self._agent_resolver(s, snap), clean_fn=prov.clean_prompt)
        st = stats(items, bool(s.parent))
        if extras:
            plan, webs = _extract_plan_and_web(items)
            st['plan'] = plan
            st['web_sources'] = webs
        st['items'] = items
        st['nfiles'] = len(self.lineage(s))
        return st

    def content(self, s):
        """一个会话整理好的条目、统计和用量，按文件状态缓存。只有子代理的记录变了时，只重算用量。"""
        snap = self._snap
        isig, sig, psig = self.signature(s, agents=False), self.signature(s), pricing.signature()
        paths_sig = tuple(sorted(self._path_map(s, snap).items()))
        with self._cache_lock:
            c = self._content.get_lru(s.id)
        need_items = not c or c['isig'] != isig or c.get('paths_sig') != paths_sig
        if need_items:
            base = {'isig': isig, 'paths_sig': paths_sig, 'sig': None, 'psig': None}
            base.update(self._assemble_stats(s, snap))
        else:
            base = dict(c)
        if base['sig'] != sig or base.get('psig') != psig:
            rows = self.spend(s)
            base['usage'] = summary(rows)
            # 每次回复的 (时间, 费用, 输出 token)，页面上按轮次加总
            base['spend'] = [(r['ts'], sum(pricing.row_parts(r) or ()), r['out']) for r in rows]
            base['sig'] = sig
            base['psig'] = psig
            need_items = True
        if need_items:
            with self._cache_lock:
                self._content.put_lru(s.id, base)
        # 返回浅拷贝并现填标题，防止并发渲染时修改缓存字典
        return dict(base, title=self._title_of(s, base['first_prompt']))

    def info(self, s):
        """详情面板用的全部信息，可直接转成 JSON。"""
        snap = self._snap
        c = self.content(s)
        current = s.cli_ids[-1]
        link = lambda x: {'page': x.page, 'title': self.summary(x)['title']}
        prov = providers.get(s.src)
        no_app = s.unlisted or s.orphan or s.src != 'claude'
        ag_ids = s.agent_ids or tuple(dict.fromkeys(re.sub(r'^agent-', '', a['cli']) for a in s.agent_files))
        sw = snap.swarms.get(current) if s.src == 'gemini' and current else None
        cb = None
        if sw or ag_ids:
            sw_sig = (sw['title'], sw['board_n'], tuple((k, v['state'], v['model']) for k, v in sw['members'].items())) if sw else None
            sig_key = (snap.ver, self.signature(s), pricing.signature(), sw_sig)
            with self._cache_lock:
                hit = self._collab.get_lru(s.id)
            if hit and hit[0] == sig_key:
                cb = hit[1]
        if cb is not None:
            cost_map = cb['cost_by_aid']
            parent_map = cb['parent_aid']
            is_sw = cb['is_swarm']
            collab_sum = cb['summary']
        elif sw or ag_ids:
            # 打开会话页轻量路径：不扫全量子代理记录，仅由内存快照与单条 usage SQL 生成工作区概览，拓扑详情留待 /api/collab 按需计算
            cost_map, parent_map = self._agent_costs_and_fast_parents(s, ag_ids, sw, snap)
            is_sw = bool(sw)
            running_n = sum(1 for aid in ag_ids if (snap.agent_meta.get(aid) or {}).get('state') == 'running')
            if is_sw:
                sw_mems = sw.get('members') or {}
                sw_cids = {v.get('cid') for k, v in sw_mems.items() if k != 'coordinator' and v.get('cid')}
                n_members = max(1, len(sw_mems)) + sum(1 for aid in ag_ids if aid not in sw_cids)
                n_msgs = sw.get('board_n', 0)
            else:
                n_members = 1 + len(ag_ids)
                n_msgs = sum(
                    1 for it in c['items']
                    if (it['kind'] == 'note' and it.get('origin') == 'peer')
                    or (it['kind'] == 'tools' and any(t.get('rel') == 'peer' for t in it['tools']))
                )
            collab_sum = {
                'is_swarm': is_sw,
                'title': (sw.get('title') if sw else '') or '',
                'members': n_members,
                'running': running_n,
                'edges': max(0, n_members - 1),
                'messages': n_msgs,
            }
            if not is_sw:
                collab_sum['approx'] = True
        else:
            cost_map, parent_map, is_sw, collab_sum = {}, {}, False, None
        subagents = [(aid, self._subagent_row(aid, snap, cost=cost_map.get(aid, 0.0),
                                              parent=parent_map.get(aid, ''), is_swarm=is_sw))
                     for aid in ag_ids]
        subagents.sort(key=lambda kv: (0 if kv[1].get('state') == 'running' else 1,
                                       str((snap.agent_meta.get(kv[0]) or {}).get('ts') or '')))
        # 若存在嵌套子代理，将子代紧排在父代之后以利工作区缩进层级阅读
        if parent_map:
            ordered_subs, by_sub = [], {aid: row for aid, row in subagents}
            kids_map = collections.defaultdict(list)
            roots_subs = []
            for aid, _row in subagents:
                p = parent_map.get(aid, '')
                if p and p in by_sub and p != aid:
                    kids_map[p].append(aid)
                else:
                    roots_subs.append(aid)
            visited_subs = set()

            def _walk_sub(cur_id):
                if cur_id in visited_subs:
                    return
                visited_subs.add(cur_id)
                ordered_subs.append(by_sub[cur_id])
                for kid in kids_map.get(cur_id, ()):
                    _walk_sub(kid)

            for rid in roots_subs:
                _walk_sub(rid)
            for aid, row in subagents:
                if aid not in visited_subs:
                    ordered_subs.append(row)
        else:
            ordered_subs = [row for _, row in subagents]
        last_fid = s.files[-1]['id'] if s.files else None
        return {
            'src': s.src, 'page': s.page, 'title': c['title'], 'id': None if no_app else s.id, 'cli': current,
            'orphan': s.orphan, 'archived': s.archived, 'cwd': s.cwd, 'proj': s.proj,
            'account': snap.accounts.get(s.account), 'org': s.org, 'store': s.store, 'version': s.version, 'origin': s.origin,
            'files': [{'id': f['cli'], 'path': f['path'], 'size': f['size'], 'current': f['id'] == last_fid} for f in s.files],
            'agents': len(ag_ids), 'subagents': ordered_subs,
            'plan': c.get('plan'), 'changed': _format_changed_info(c.get('changed'), s.cwd),
            'web_sources': c.get('web_sources') or [],
            'collab_summary': collab_sum,
            'created': s.created or None, 'first': c['first'], 'last': c['last'],
            'model': s.model, 'model_name': pricing.model_name(s.model) if s.model else '', 'effort': s.effort,
            'permission': s.permission, 'turns': s.turns, 'branches': s.branches,
            'status': s.status if any(s.status.values()) else None,
            'counts': {'prompts': c['n_user'], 'replies': c['n_asst'], 'tools': c['n_tools'], 'shots': c['n_shots'],
                       'images': c['n_images'], 'sent': c['n_sent'], 'changed': len(c['changed']),
                       'compact': c['n_compact'], 'branch': c['n_branch'], 'records': c['nfiles']},
            'tools': c['tool_counts'][:10], 'usage': c['usage'], 'size': s.size,
            'first_prompt': c['first_prompt'], 'last_prompt': c['last_prompt'],
            'parent': link(s.parent) if s.parent else None,
            'children': [link(x) for x in snap.children_of.get(s.id, ())],
            'link': None if no_app else 'claude://claude.ai/epitaxy/' + s.id,
            'resume': prov.resume_prefix + current}

    def agent_content(self, agent_id):
        """一个子代理自己的对话，整理成和会话一样的条目（含用量与单轮费用）。没有这份记录时返回 None。"""
        snap = self._snap
        f = snap.agents.get(agent_id)
        if not f:
            return None
        afs = snap.agent_files_by_id.get(agent_id) or [f]
        owner = snap.agent_file_owner.get(f['id'])
        paths_sig = tuple(sorted(self._path_map(owner, snap).items()))
        sig = (tuple((af['id'], af['off']) for af in afs), pricing.signature(), paths_sig)
        cache_key = 'agent:' + agent_id
        with self._cache_lock:
            c = self._content.get_lru(cache_key)
        if c and c['sig'] == sig:
            title = '子代理：' + (snap.agent_labels.get(agent_id) or c['first_prompt'][:40] or agent_id)
            return dict(c, title=title)
        prov = providers.get(f['src'])
        is_codex = f['src'] == 'codex'
        cutoffs = _segment_cutoffs(afs) if is_codex else None
        links = {}
        recs = self._records(afs, links, cutoffs=cutoffs, segmented=is_codex)
        items = assemble(recs, links, set(), False, has_branches=prov.has_branches,
                         resolve_agent=self._agent_resolver(owner, snap), clean_fn=prov.clean_prompt)
        rows = sorted(self.index.usage([af['id'] for af in afs]), key=lambda r: (ts_us(r['ts']), r['ts'] or ''))
        c = {'sig': sig, 'items': items, 'nfiles': len(afs)}
        c.update(stats(items))
        plan, webs = _extract_plan_and_web(items)
        c['plan'] = plan
        c['web_sources'] = webs
        c['usage'] = summary(rows)
        c['spend'] = [(r['ts'], sum(pricing.row_parts(r) or ()), r['out']) for r in rows]
        kids = []
        for it in items:
            if it['kind'] == 'tools':
                for t in it['tools']:
                    if t.get('rel') == 'spawn':
                        for cid in t.get('agents') or ([t['agent']] if t.get('agent') else ()):
                            if cid and cid != agent_id and cid in snap.agents and cid not in kids:
                                kids.append(cid)
        c['child_agents'] = kids
        with self._cache_lock:
            self._content.put_lru(cache_key, c)
        title = '子代理：' + (snap.agent_labels.get(agent_id) or c['first_prompt'][:40] or agent_id)
        return dict(c, title=title)

    def agent_session(self, agent_id, content=None):
        """构造供子代理详情页渲染用的 Session 对象（补齐模型、推理强度、归属项目与来源）。"""
        snap = self._snap
        f = snap.agents.get(agent_id)
        if not f:
            return None
        afs = snap.agent_files_by_id.get(agent_id) or [f]
        owner = snap.agent_file_owner.get(f['id'])
        am = snap.agent_meta.get(agent_id) or {}
        c = content if content is not None else (self.agent_content(agent_id) or {})
        u = c.get('usage') or {}
        model = am.get('model') or next((m['model'] for m in u.get('models') or () if m.get('model')), '')
        effort = am.get('effort') or next((e['effort'] for e in u.get('efforts') or () if e.get('effort')), '')
        cwd = (owner.cwd if owner else '') or next((af['cwd'] for af in afs if af['cwd']), '') or ''
        proj = owner.proj if owner else (project(cwd) if cwd else '子代理')
        return Session(src=f['src'], id='agent:' + agent_id, page='', cwd=cwd, proj=proj,
                       model=model, effort=effort, origin=am.get('origin') or (owner.origin if owner else ''),
                       version=am.get('version') or (owner.version if owner else ''),
                       account=owner.account if owner else '', size=sum(af['size'] for af in afs))

    def agent_info(self, agent_id, content=None):
        """子代理页详情抽屉用的全部信息。"""
        snap = self._snap
        f = snap.agents.get(agent_id)
        if not f:
            return None
        afs = snap.agent_files_by_id.get(agent_id) or [f]
        c = content if content is not None else self.agent_content(agent_id)
        if not c:
            return None
        owner = snap.agent_file_owner.get(f['id'])
        cb = self._collab_bundle(owner, snap) if owner else None
        if cb:
            true_kids = cb['children_by_aid'].get(agent_id, ())
            cost_map = cb['cost_by_aid']
            is_sw = cb['is_swarm']
            sub_rows = [self._subagent_row(cid, snap, cost=cost_map.get(cid, 0.0), parent=agent_id, is_swarm=is_sw)
                        for cid in true_kids]
            peers = cb['peers_by_aid'].get(agent_id) or []
        else:
            true_kids = c.get('child_agents') or ()
            sub_rows = [self._subagent_row(cid, snap, parent=agent_id) for cid in true_kids]
            peers = []
        am = snap.agent_meta.get(agent_id) or {}
        ps = self.agent_session(agent_id, content=c)
        prov = providers.get(f['src'])
        last_fid = afs[-1]['id']
        return {
            'src': f['src'], 'page': '', 'title': c['title'], 'id': None, 'cli': agent_id,
            'is_agent': True, 'agent_state': am.get('state') or '', 'agent_role': am.get('role') or '',
            'agent_path': am.get('path') or '',
            'orphan': False, 'archived': False, 'cwd': ps.cwd, 'proj': ps.proj,
            'account': snap.accounts.get(owner.account) if owner else None, 'org': owner.org if owner else '',
            'store': owner.store if owner else '', 'version': ps.version, 'origin': ps.origin,
            'files': [{'id': af['cli'], 'path': af['path'], 'size': af['size'], 'current': af['id'] == last_fid} for af in afs],
            'agents': len(sub_rows),
            'subagents': sub_rows,
            'peers': peers,
            'plan': c.get('plan'), 'changed': _format_changed_info(c.get('changed'), ps.cwd),
            'web_sources': c.get('web_sources') or [],
            'collab_summary': None,
            'created': None, 'first': c['first'], 'last': c['last'],
            'model': ps.model, 'model_name': pricing.model_name(ps.model) if ps.model else '', 'effort': ps.effort,
            'permission': '', 'turns': None, 'branches': (), 'status': None,
            'counts': {'prompts': c['n_user'], 'replies': c['n_asst'], 'tools': c['n_tools'], 'shots': c['n_shots'],
                       'images': c['n_images'], 'sent': c['n_sent'], 'changed': len(c['changed']),
                       'compact': c['n_compact'], 'branch': c['n_branch'], 'records': len(afs)},
            'tools': c['tool_counts'][:10], 'usage': c['usage'], 'size': ps.size,
            'first_prompt': c['first_prompt'], 'last_prompt': c['last_prompt'],
            'owner': {'page': owner.page, 'title': self.summary(owner)['title']} if owner else None,
            'parent': None, 'children': [], 'link': None,
            'resume': (prov.resume_prefix + agent_id) if f['src'] == 'gemini' else ''}

    def agent_owner(self, agent_id):
        """子代理属于哪个会话（O(1) 文件归属表查找，统一覆盖 Claude / Codex / Gemini）。"""
        snap = self._snap
        f = snap.agents.get(agent_id)
        return snap.agent_file_owner.get(f['id']) if f else None

    def find(self, key):
        """按页面编号前缀或标题片段找会话，返回匹配列表。"""
        snap = self._snap
        key = key.strip().lower()
        exact = [s for s in snap.sessions if s.page == key or s.id.lower() == key]
        if exact:
            return exact
        sums = self.summaries(snap.sessions)
        return [s for s in snap.sessions
                if s.page.startswith(key) or key in sums[s.id]['title'].lower()]

    def state(self, s=None):
        """内容指纹：变了就说明磁盘上有新记录。页面据此实时更新。"""
        snap = self._snap
        # 应用或 CLI 里改了标题、归档了，认出了账号，也算有变化
        def sw_meta(x):
            if x.src != 'gemini' or not x.cli_ids:
                return None
            sw = snap.swarms.get(x.cli_ids[-1])
            if not sw:
                return None
            return (sw['title'], sw['board_n'], tuple((k, v['state'], v['model']) for k, v in sw['members'].items()))

        meta = lambda x: (x.record_title, x.file_title, x.archived, x.orphan, x.status['status_detail'],
                          (snap.accounts.get(x.account) or {}).get('name'), sw_meta(x))
        if s:
            sig = (self.signature(s), meta(s))
            return '%08x' % (zlib.crc32(repr(sig).encode('utf-8')) & 0xffffffff)
        with self._cache_lock:
            hit = self._state_cache
            if hit and hit[0] == snap.ver:
                return hit[1]
        sig = tuple((x.id, meta(x), tuple((f['id'], f['off']) for f in list(x.files) + list(x.agent_files)))
                    for x in snap.sessions)
        val = '%08x' % (zlib.crc32(repr(sig).encode('utf-8')) & 0xffffffff)
        with self._cache_lock:
            if self._snap.ver == snap.ver:
                self._state_cache = (snap.ver, val)
        return val

    def search(self, query, tools=False, per_session=8, src=None):
        """全文搜索 → [{session, n, hits}]，按会话最后活动时间倒序。src 只搜一种来源（claude / codex / gemini）。

        空格分开的每个词都要出现在同一条消息里。同一条消息的副本只算一次，优先按 r['sid'] 归入原始创建会话。
        """
        terms = [t.lower() for t in query.split()]
        if not terms:
            return []
        snap = self._snap
        allow = [fid for fid, s in snap.owner.items() if not src or s.src == src]
        if not allow:
            return []
        rows = self.index.search(terms, tools, files=allow)
        by_cli_get, owner_get = snap.by_cli.get, snap.owner.get
        cands = []
        for r in rows:
            sid = r['sid']
            s = (by_cli_get(sid) if sid else None) or owner_get(r['file'])
            if s is None or (src and s.src != src):
                continue
            cands.append((s, r))
        cands.sort(key=lambda sr: (sr[0].created, ts_us(sr[1]['ts']), sr[1]['id']))
        seen, groups = set(), collections.OrderedDict()
        flat = lambda x: re.sub(r'\s+', ' ', x)
        for s, r in cands:
            if r['uuid'] in seen:
                continue
            seen.add(r['uuid'])
            prov = providers.get(s.src)
            text = prov.clean_prompt(r['text'] or '') if r['kind'] != 'assistant' else (r['text'] or '')
            tool = (r['tool'] or '') if tools else ''
            low_text, low_tool = text.lower(), tool.lower()
            if not all(t in low_text or t in low_tool for t in terms):
                continue
            u = short_uid(r['uuid'])
            in_text = [t for t in terms if t in low_text]
            if len(in_text) == len(terms):
                who, anchor, body, term = ('asst' if r['kind'] == 'assistant' else 'user'), 'm-' + u, text, terms[0]
                i = body.lower().find(term)
            else:
                term = [t for t in terms if t not in low_text][0]
                body = tool
                i = body.lower().find(term)
                if r['kind'] == 'assistant':
                    k = body.count('\n', 0, max(0, i))
                    anchor = ('t-%s_%d' % (u, k)) if k > 0 else ('t-' + u)
                else:
                    anchor = 'r-' + u
                who = 'tool'
            g = groups.setdefault(s.id, {'session': s, 'n': 0, 'hits': []})
            g['n'] += 1
            if len(g['hits']) < per_session:
                g['hits'].append({'ts': r['ts'], 'who': who, 'anchor': anchor, 'pre': flat(body[max(0, i - 40):i]),
                                  'hit': body[i:i + len(term)], 'post': flat(body[i + len(term):i + len(term) + 90])})
        out = list(groups.values())
        sums = self.summaries([g['session'] for g in out])
        out.sort(key=lambda g: (ts_us(sums[g['session'].id]['last']), sums[g['session'].id]['last']), reverse=True)
        return out
