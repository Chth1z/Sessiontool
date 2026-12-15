"""把 .jsonl 会话记录增量解析进 SQLite 索引。

记录文件只会追加，所以索引记住每个文件读到的位置，下次只读新增的部分。
索引里只存文字和位置；图片、工具的完整输入输出留在原文件里，用到时按偏移量取。
每次回复的 token 用量、额度快照与搜索正文分表存放，rec 表保持紧凑；全文搜索在支持 FTS5 trigram 时直接走倒排索引。
各来源的格式解析委托给 providers（claude / codex / gemini），本模块只负责存储与增量调度。
"""
import contextlib
import hashlib
import json
import os
import sqlite3
import threading

from . import providers
from .util import file_stamp, load_json_dict

SCHEMA = 18

DDL = """
CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT UNIQUE, src TEXT, cli TEXT, size INT, mtime INT, off INT, guard TEXT,
                   title TEXT, cwd TEXT, email TEXT, org TEXT, ctx TEXT);
CREATE TABLE rec(id INTEGER PRIMARY KEY, file INT, off INT, uuid TEXT, parent TEXT, ts TEXT, sid TEXT,
                 kind TEXT, data TEXT);
CREATE INDEX rec_file ON rec(file, off);
CREATE TABLE search_text(rec_id INTEGER PRIMARY KEY, file INT, ts TEXT, text TEXT);
CREATE INDEX search_text_file ON search_text(file);
CREATE INDEX search_text_ts ON search_text(ts DESC, rec_id DESC);
CREATE TABLE search_tool(rec_id INTEGER PRIMARY KEY, file INT, ts TEXT, tool TEXT);
CREATE INDEX search_tool_file ON search_tool(file);
CREATE INDEX search_tool_ts ON search_tool(ts DESC, rec_id DESC);
CREATE TABLE usage(file INT, off INT, mid TEXT, ts TEXT, sid TEXT, model TEXT, effort TEXT, speed TEXT,
                   inp INT, out INT, cr INT, cw5 INT, cw1h INT, web INT, think INT);
CREATE INDEX usage_file ON usage(file);
CREATE INDEX usage_mid ON usage(mid);
CREATE TABLE quota(file INT, ts TEXT, src TEXT, acct TEXT, fh REAL, sd REAL, extra TEXT);
CREATE INDEX quota_file ON quota(file);
CREATE TABLE sess_cache(id TEXT PRIMARY KEY, isig TEXT, sig TEXT, psig TEXT, data TEXT);
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
"""
FTS_STMTS = (
    "CREATE VIRTUAL TABLE search_fts USING fts5(text, content='search_text', content_rowid='rec_id', tokenize='trigram')",
    "CREATE TRIGGER search_text_ai AFTER INSERT ON search_text BEGIN "
    "INSERT INTO search_fts(rowid, text) VALUES (new.rec_id, new.text); END",
    "CREATE TRIGGER search_text_ad AFTER DELETE ON search_text BEGIN "
    "INSERT INTO search_fts(search_fts, rowid, text) VALUES('delete', old.rec_id, old.text); END",
)
USAGE_COLS = ('mid', 'ts', 'sid', 'model', 'effort', 'speed', 'inp', 'out', 'cr', 'cw5', 'cw1h', 'web', 'think')
_USAGE_COLS_ALL = ','.join(USAGE_COLS)
# 同一次回复（mid 相同）可能因流式增量或跨文件复制出现多行：优先取非零且输出最完整的一行，平局取最早文件 / 靠后偏移
_USAGE_PICK = (
    'MAX((CASE WHEN inp+out+cr+cw5+cw1h+web>0 THEN 2305843009213693952 ELSE 0 END) '
    '+ (min(out, 134217727) << 34) '
    '+ ((16777215 - min(file, 16777215)) << 10) '
    '+ min(off >> 10, 1023)) AS _k'
)
SEARCH_KINDS = frozenset(('user', 'assistant', 'queued'))


class _LazyExtra:
    """延迟加载来源辅助元数据（如 Antigravity 的 conversations/<id>.db），仅在实际需要查询时才打开外部库。"""
    __slots__ = ('_prov', '_path', '_data')

    def __init__(self, prov, path):
        self._prov = prov
        self._path = path
        self._data = None

    def get(self, key, default=None):
        if self._data is None:
            self._data = self._prov.load_extra(self._path) or {}
        return self._data.get(key, default)


@contextlib.contextmanager
def _write_tx(con):
    """显式 BEGIN IMMEDIATE 写事务：多进程并发下串行化写锁，异常时安全回滚。"""
    con.execute('BEGIN IMMEDIATE')
    try:
        yield
        if con.in_transaction:
            con.execute('COMMIT')
    except BaseException:
        if con.in_transaction:
            with contextlib.suppress(sqlite3.Error):
                con.execute('ROLLBACK')
        raise


class Index:
    def __init__(self, sources):
        self.sources = sources
        os.makedirs(sources.home, exist_ok=True)
        self.path = os.path.join(sources.home, 'index.db')
        self.lock = threading.Lock()
        self._con_lock = threading.Lock()
        self._cons = set()
        self.local = threading.local()
        self.has_fts = False
        self.epoch = 0
        self._stamps = None
        self._db_stamp = None
        con = self.con()
        if not self._check_schema(con):
            self._init_schema(con, force=False)

    def _check_schema(self, con):
        try:
            row = con.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
        except sqlite3.OperationalError:
            row = None
        if not row or row[0] != str(SCHEMA):
            return False
        fts_row = con.execute("SELECT v FROM meta WHERE k='fts'").fetchone()
        self.has_fts = bool(fts_row and fts_row[0] == '1')
        return True

    def _init_schema(self, con, force=False):
        with _write_tx(con):
            if not force and self._check_schema(con):
                return
            for stmt in (
                'DROP TRIGGER IF EXISTS search_text_ai',
                'DROP TRIGGER IF EXISTS search_text_ad',
                'DROP TABLE IF EXISTS search_fts',
                'DROP TABLE IF EXISTS search_text',
                'DROP TABLE IF EXISTS search_tool',
                'DROP TABLE IF EXISTS rec',
                'DROP TABLE IF EXISTS files',
                'DROP TABLE IF EXISTS usage',
                'DROP TABLE IF EXISTS quota',
                'DROP TABLE IF EXISTS sess_cache',
                'DROP TABLE IF EXISTS meta',
            ):
                con.execute(stmt)
            for stmt in (s.strip() for s in DDL.split(';') if s.strip()):
                con.execute(stmt)
            self.has_fts = False
            try:
                for stmt in FTS_STMTS:
                    con.execute(stmt)
                self.has_fts = True
            except sqlite3.OperationalError:
                self.has_fts = False
            con.execute("INSERT INTO meta VALUES('schema', ?)", (str(SCHEMA),))
            con.execute("INSERT INTO meta VALUES('fts', ?)", ('1' if self.has_fts else '0',))
        # 升级或重建后尝试启用增量回收并紧缩空闲页；若有其他进程正持读连接则安全跳过 VACUUM
        with contextlib.suppress(sqlite3.OperationalError):
            con.execute('PRAGMA auto_vacuum=INCREMENTAL')
            con.execute('VACUUM')
        self._stamps = {}
        self._db_stamp = self._cur_db_stamp()
        self.epoch += 1

    def reset(self):
        """在线重建索引表结构（无需删除数据库文件，兼容后台正在运行的 serve 进程）。"""
        with self.lock:
            self._init_schema(self.con(), force=True)

    def _cur_db_stamp(self):
        return (file_stamp(self.path), file_stamp(self.path + '-wal'))

    def con(self):
        con = getattr(self.local, 'con', None)
        if con is None:
            con = sqlite3.connect(self.path, timeout=60, isolation_level=None)
            con.row_factory = sqlite3.Row
            con.execute('PRAGMA journal_mode=WAL')
            con.execute('PRAGMA synchronous=NORMAL')
            con.execute('PRAGMA cache_size=-32000')
            con.execute('PRAGMA temp_store=MEMORY')
            con.execute('PRAGMA mmap_size=268435456')
            self.local.con = con
            with self._con_lock:
                self._cons.add(con)
        return con

    def close(self):
        con = getattr(self.local, 'con', None)
        if con is not None:
            self.local.con = None
            with self._con_lock:
                self._cons.discard(con)
            con.close()

    def close_all(self):
        self.local.con = None
        with self._con_lock:
            cons = list(self._cons)
            self._cons.clear()
        for c in cons:
            with contextlib.suppress(sqlite3.Error):
                c.close()

    # ---------- 同步 ----------

    @staticmethod
    def _guard(path, off):
        """已读部分末尾的指纹，用来确认文件确实只是被追加。"""
        if off <= 0:
            return ''
        with open(path, 'rb') as f:
            f.seek(max(0, off - 256))
            return hashlib.sha1(f.read(min(off, 256))).hexdigest()

    def _load_stamps(self, con):
        return {r['path']: (r['id'], r['size'], r['mtime'], r['off'])
                for r in con.execute('SELECT id, path, size, mtime, off FROM files')}

    def sync(self, progress=None):
        """让索引与磁盘一致，返回有变化的文件数。磁盘与数据库均未变动时零 SQL 直接返回。"""
        with self.lock:
            disk = self.sources.transcripts_with_stat()
            cur_db = self._cur_db_stamp()
            ext_changed = self._stamps is not None and cur_db != self._db_stamp
            if self._stamps is not None and not ext_changed:
                stamps = self._stamps
                if len(disk) == len(stamps) and all(
                    (st := stamps.get(p)) is not None and st[1] == fsize and st[2] == fmtime
                    for p, _src, fsize, fmtime in disk
                ):
                    return 0

            con = self.con()
            if ext_changed and not self._check_schema(con):
                self._init_schema(con, force=False)
            stamps = self._load_stamps(con)
            if len(disk) == len(stamps) and all(
                (st := stamps.get(p)) is not None and st[1] == fsize and st[2] == fmtime
                for p, _src, fsize, fmtime in disk
            ):
                changed_by_ext = ext_changed and stamps != self._stamps
                self._stamps = stamps
                self._db_stamp = cur_db
                if changed_by_ext:
                    self.epoch += 1
                    return 1
                return 0

            freed = False
            n_changed = 0
            with _write_tx(con):
                known = {r['path']: r for r in con.execute('SELECT * FROM files')}
                todo = []
                for p, src, fsize, fmtime in disk:
                    k = known.pop(p, None)
                    if not k or k['size'] != fsize or k['mtime'] != fmtime:
                        todo.append((p, src, fsize, fmtime, k))
                n_changed = len(todo) + len(known)
                if n_changed:
                    next_id = con.execute('SELECT COALESCE(MAX(id), 0) FROM rec').fetchone()[0] + 1
                    for i, (p, src, fsize, fmtime, k) in enumerate(todo, 1):
                        if progress:
                            progress(i, len(todo), p, fsize - (k['off'] if k else 0))
                        next_id, did_reset = self._parse(con, p, src, fsize, fmtime, k, next_id)
                        freed = freed or did_reset
                        if i % 32 == 0 and i < len(todo):
                            con.execute('COMMIT')
                            con.execute('BEGIN IMMEDIATE')
                            next_id = max(next_id, con.execute('SELECT COALESCE(MAX(id), 0) FROM rec').fetchone()[0] + 1)
                    if known:
                        freed = True
                        for k in known.values():
                            for table in ('rec', 'search_text', 'search_tool', 'usage', 'quota'):
                                con.execute('DELETE FROM %s WHERE file=?' % table, (k['id'],))
                            con.execute('DELETE FROM files WHERE id=?', (k['id'],))
            if freed:
                with contextlib.suppress(sqlite3.OperationalError):
                    con.execute('PRAGMA incremental_vacuum(2000)')
            self._stamps = self._load_stamps(con)
            self._db_stamp = self._cur_db_stamp()
            if n_changed or ext_changed:
                self.epoch += 1
            return n_changed or (1 if ext_changed else 0)

    def _parse(self, con, path, src, fsize, fmtime, known, next_id):
        prov = providers.get(src)
        start, ctx, did_reset = 0, {}, False
        meta = {'title': None, 'cwd': None, 'email': None, 'org': None}
        if known is None:
            known = con.execute('SELECT * FROM files WHERE path=?', (path,)).fetchone()
        if known:
            fid, cli = known['id'], known['cli']
            if fsize >= known['off'] and self._guard(path, known['off']) == known['guard']:
                start = known['off']
                meta = {k: known[k] for k in meta}
                ctx = load_json_dict(known['ctx'])
            else:
                did_reset = True
                for table in ('rec', 'search_text', 'search_tool', 'usage', 'quota'):
                    con.execute('DELETE FROM %s WHERE file=?' % table, (fid,))
        else:
            cli = prov.file_cli(path)
            fid = con.execute('INSERT INTO files(path, src, cli, size, mtime, off, guard) VALUES(?,?,?,0,0,0,?)',
                              (path, src, cli, '')).lastrowid
        init_ctx = getattr(prov.module, 'init_ctx', None)
        if init_ctx:
            init_ctx(ctx, cli)
        init_file_ctx = getattr(prov.module, 'init_file_ctx', None)
        if init_file_ctx:
            init_file_ctx(ctx, path)
        extra = _LazyExtra(prov, path) if getattr(prov.module, 'load_extra', None) else None
        rows, s_texts, s_tools, uses, quotas, off = [], [], [], [], [], start
        last_ts = ctx.get('ts', '')
        if not last_ts and known and start:
            row = con.execute('SELECT ts FROM rec WHERE file=? ORDER BY off DESC LIMIT 1', (fid,)).fetchone()
            last_ts = row[0] if row else ''
        sidechain = prov.is_agent_file(path)

        def flush():
            if rows:
                con.executemany('INSERT INTO rec(id,file,off,uuid,parent,ts,sid,kind,data) VALUES(?,?,?,?,?,?,?,?,?)', rows)
                del rows[:]
            if s_texts:
                con.executemany('INSERT INTO search_text(rec_id,file,ts,text) VALUES(?,?,?,?)', s_texts)
                del s_texts[:]
            if s_tools:
                con.executemany('INSERT INTO search_tool(rec_id,file,ts,tool) VALUES(?,?,?,?)', s_tools)
                del s_tools[:]
            if uses:
                con.executemany('INSERT INTO usage(file,off,%s) VALUES(?,?%s)' % (','.join(USAGE_COLS), ',?' * len(USAGE_COLS)), uses)
                del uses[:]
            if quotas:
                con.executemany('INSERT INTO quota(file,ts,src,acct,fh,sd,extra) VALUES(?,?,?,?,?,?,?)', quotas)
                del quotas[:]

        def add_row(uuid, parent, ts, sid, kind, data, text, tool):
            nonlocal next_id
            rid = next_id
            next_id += 1
            rows.append((rid, fid, off, uuid, parent, ts, sid, kind,
                         json.dumps(data, ensure_ascii=False) if data is not None else None))
            if not sidechain and kind in SEARCH_KINDS and not (isinstance(data, dict) and data.get('meta')):
                if text:
                    s_texts.append((rid, fid, ts, text))
                if tool:
                    s_tools.append((rid, fid, ts, tool))

        def used(use, sid):
            use.setdefault('ts', last_ts)
            use.setdefault('sid', sid or '')
            uses.append((fid, off) + tuple(use[k] for k in USAGE_COLS))

        def emit_linear(recs, use):
            sid = ctx.get('sid')
            for i, (kind, data, text, tool) in enumerate(recs):
                # 无内置 uuid 的来源：前置文件编号与字节偏移（同偏移多记录拼 _序号），多段同 sid 文件零碰撞且检索锚点严格一致
                uuid = '%x_%08x%s-%s' % (fid, off & 0xffffffff, '' if i == 0 else '_%d' % i, sid or fid)
                add_row(uuid, ctx.get('last'), last_ts, sid, kind, data, text, tool)
                ctx['last'] = uuid
            if use:
                used(use, sid)
            q = ctx.pop('_quota', None)
            if q:
                ex = json.dumps(q['extra'], ensure_ascii=False, separators=(',', ':')) if q.get('extra') else None
                quotas.append((fid, q['ts'] or last_ts, src, q.get('acct') or '', q.get('fh'), q.get('sd'), ex))

        parse_line = getattr(prov.module, 'parse_line', None)
        index_line = getattr(prov.module, 'index_line', None)
        ts_key = getattr(prov.module, 'TS_KEY', 'timestamp')
        with open(path, 'rb') as f:
            f.seek(start)
            while True:
                line = f.readline()
                if not line:
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    if not line.endswith(b'\n'):
                        break           # 正在写入的半行，下次再读
                    off += len(line)
                    continue
                if isinstance(d, dict):
                    if parse_line:
                        last_ts = d.get(ts_key) or last_ts
                        emit_linear(*parse_line(d, ctx, extra))
                    elif index_line:
                        rec, use = index_line(d, ctx, meta, sidechain)
                        if rec:
                            last_ts = d.get(ts_key) or last_ts
                            uid, parent, sid, kind, data, text, tool = rec
                            add_row(uid, parent, last_ts, sid, kind, data, text, tool)
                            if use:
                                used(use, sid)
                off += len(line)
                if len(rows) + len(uses) >= 2000:
                    flush()
        flush()
        prov.module.finalize_meta(ctx, meta, last_ts)
        con.execute('UPDATE files SET size=?, mtime=?, off=?, guard=?, title=?, cwd=?, email=?, org=?, ctx=? WHERE id=?',
                    (fsize, fmtime, off, self._guard(path, off), meta['title'], meta['cwd'],
                     meta['email'], meta['org'], json.dumps(ctx, ensure_ascii=False) if ctx else None, fid))
        return next_id, did_reset

    # ---------- 读取 ----------

    def files(self):
        return [dict(r) for r in self.con().execute('SELECT * FROM files ORDER BY path')]

    def nonempty_files(self):
        """至少含有一条非连接记录或用量记录的文件编号集合（利用文件索引早停，避免扫全表）。"""
        return {r[0] for r in self.con().execute(
            "SELECT id FROM files f WHERE EXISTS (SELECT 1 FROM rec r WHERE r.file=f.id AND r.kind!='link' LIMIT 1) "
            "OR EXISTS (SELECT 1 FROM usage u WHERE u.file=f.id LIMIT 1)")}

    def rows(self, file_id, start=0):
        """一份记录里的各行（start：只要从这个位置起的），按位置排。"""
        return self.con().execute('SELECT id,file,off,uuid,parent,ts,sid,kind,data FROM rec WHERE file=? AND off>=? ORDER BY off',
                                  (file_id, start)).fetchall()

    def raw(self, file_id, off):
        """按索引里登记过的位置，从原文件读回完整的一行。返回 (这一行, 来源)。"""
        con = self.con()
        if not con.execute('SELECT 1 FROM rec WHERE file=? AND off=?', (file_id, off)).fetchone():
            return None, None
        row = con.execute('SELECT path, src FROM files WHERE id=?', (file_id,)).fetchone()
        try:
            with open(row['path'], 'rb') as f:
                f.seek(off)
                return json.loads(f.readline()), row['src']
        except (OSError, ValueError):
            return None, None

    def usage(self, files=None):
        """每次回复的用量，同一次回复（消息编号相同）优先取非零且输出最完整的一份。files 限定在这些文件里。"""
        where = ' WHERE file IN (%s)' % ','.join('%d' % int(f) for f in files) if files is not None else ''
        if files is not None and not files:
            return []
        return self.con().execute(
            'SELECT file, %s, %s FROM usage%s GROUP BY mid ORDER BY ts'
            % (_USAGE_COLS_ALL, _USAGE_PICK, where)
        ).fetchall()

    def usage_by_file(self):
        """按 (文件, 消息编号) 去重后的全部用量行，供批量汇总每个会话自身花费（避免跨会话同 mid 互相挤掉）。"""
        return self.con().execute(
            'SELECT file, %s, %s FROM usage GROUP BY file, mid ORDER BY ts'
            % (_USAGE_COLS_ALL, _USAGE_PICK)
        ).fetchall()

    def usage_stats(self):
        """统计页专用的去重用量原始元组（免除 ORDER BY 与 sqlite3.Row 包装开销）。"""
        cur = self.con().cursor()
        cur.row_factory = None
        return cur.execute(
            'SELECT file, %s, %s FROM usage GROUP BY mid' % (_USAGE_COLS_ALL, _USAGE_PICK)
        ).fetchall()

    def quotas(self, src=None):
        """各记录里提取到的额度窗口快照（如 Codex 的 rate_limits）。"""
        if src:
            return self.con().execute('SELECT file, ts, src, acct, fh, sd, extra FROM quota WHERE src=? ORDER BY ts', (src,)).fetchall()
        return self.con().execute('SELECT file, ts, src, acct, fh, sd, extra FROM quota ORDER BY ts').fetchall()

    def load_sess_cache(self):
        """批量读取持久化的会话汇总缓存：{session_id: (isig, sig, psig, data_json)}。"""
        return {r[0]: (r[1], r[2], r[3], r[4]) for r in self.con().execute('SELECT id, isig, sig, psig, data FROM sess_cache')}

    def save_sess_cache(self, entries, keep_ids=None):
        """批量写回会话汇总缓存（可选顺手清理已删除的会话）。"""
        if not entries and keep_ids is None:
            return
        with self.lock:
            con = self.con()
            with contextlib.suppress(sqlite3.OperationalError):
                with _write_tx(con):
                    if entries:
                        con.executemany('INSERT OR REPLACE INTO sess_cache(id,isig,sig,psig,data) VALUES(?,?,?,?,?)', entries)
                    if keep_ids is not None:
                        existing = {r[0] for r in con.execute('SELECT id FROM sess_cache')}
                        stale = [(sid,) for sid in existing if sid not in keep_ids]
                        if stale:
                            con.executemany('DELETE FROM sess_cache WHERE id=?', stale)
                self._db_stamp = self._cur_db_stamp()

    def search(self, terms, tools=False, limit=3000, files=None):
        """每个词都要出现在同一条消息里（文字；tools=True 时工具调用与输出也算）。
        按时间倒序（最新命中优先）取候选，避免高频词命中超过上限时把近期会话截断丢弃；
        默认搜正文时含 3 字及以上关键词走 FTS5 trigram 倒排索引，短词扫描紧凑且带时间索引的 search_text 表。"""
        if files is not None and not files:
            return []
        file_clause = ' AND %s.file IN (%s)' % ('%s', ','.join('%d' % int(f) for f in files)) if files is not None else ''
        esc_like = lambda t: '%' + t.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        con = self.con()
        if not tools:
            fts_terms = [t for t in terms if len(t) >= 3]
            conds = ["st.text LIKE ? ESCAPE '\\'" for _ in terms]
            args = [esc_like(t) for t in terms]
            if self.has_fts and fts_terms:
                match = ' '.join('"' + t.replace('"', '""') + '"' for t in fts_terms)
                sql = ("WITH m AS (SELECT st.rec_id, st.file, st.ts, st.text "
                       "FROM search_fts fts JOIN search_text st ON st.rec_id=fts.rowid "
                       "WHERE search_fts MATCH ? AND " + ' AND '.join(conds)
                       + (file_clause % 'st' if file_clause else '') + " ORDER BY st.ts DESC, st.rec_id DESC LIMIT ?) "
                       "SELECT r.id,m.file,r.uuid,m.ts,r.sid,r.kind,'' AS data,m.text,'' AS tool "
                       "FROM m JOIN rec r ON r.id=m.rec_id ORDER BY m.ts DESC, r.id DESC")
                return con.execute(sql, [match] + args + [limit]).fetchall()
            sql = ("WITH m AS (SELECT st.rec_id, st.file, st.ts, st.text FROM search_text st "
                   "WHERE " + ' AND '.join(conds)
                   + (file_clause % 'st' if file_clause else '') + " ORDER BY st.ts DESC, st.rec_id DESC LIMIT ?) "
                   "SELECT r.id,m.file,r.uuid,m.ts,r.sid,r.kind,'' AS data,m.text,'' AS tool "
                   "FROM m JOIN rec r ON r.id=m.rec_id ORDER BY m.ts DESC, r.id DESC")
            return con.execute(sql, args + [limit]).fetchall()

        # tools=True：任一命中必须先包含最长的词（优先走 FTS5 缩小 text 候选，再与 tool 候选求并集，最后核验全部词）
        pick_i = max(range(len(terms)), key=lambda i: len(terms[i]))
        t0 = terms[pick_i]
        lk0 = esc_like(t0)
        f_sub_and = (' AND st.file IN (%s)' % ','.join('%d' % int(f) for f in files)) if files is not None else ''
        f_tool_and = (' AND file IN (%s)' % ','.join('%d' % int(f) for f in files)) if files is not None else ''
        cand_args = []
        if self.has_fts and len(t0) >= 3:
            text_q = ("SELECT st.rec_id, st.ts FROM search_fts fts JOIN search_text st ON st.rec_id=fts.rowid "
                      "WHERE search_fts MATCH ? AND st.text LIKE ? ESCAPE '\\'" + f_sub_and)
            cand_args += ['"' + t0.replace('"', '""') + '"', lk0]
        else:
            text_q = "SELECT st.rec_id, st.ts FROM search_text st WHERE st.text LIKE ? ESCAPE '\\'" + f_sub_and
            cand_args += [lk0]
        tool_q = "SELECT rec_id, ts FROM search_tool WHERE tool LIKE ? ESCAPE '\\'" + f_tool_and
        cand_args += [lk0]
        conds, extra_args = [], []
        for i, t in enumerate(terms):
            if i == pick_i:
                continue
            lk = esc_like(t)
            conds.append("(COALESCE(st.text,'') LIKE ? ESCAPE '\\' OR COALESCE(tl.tool,'') LIKE ? ESCAPE '\\')")
            extra_args += [lk, lk]
        where_rest = (' WHERE ' + ' AND '.join(conds)) if conds else ''
        sql = ("WITH cand AS (" + text_q + " UNION " + tool_q + "), "
               "m AS (SELECT c.rec_id, c.ts, COALESCE(st.text,'') AS text, COALESCE(tl.tool,'') AS tool "
               "FROM cand c LEFT JOIN search_text st ON st.rec_id=c.rec_id LEFT JOIN search_tool tl ON tl.rec_id=c.rec_id"
               + where_rest + " ORDER BY c.ts DESC, c.rec_id DESC LIMIT ?) "
               "SELECT r.id,r.file,r.uuid,m.ts,r.sid,r.kind,'' AS data,m.text,m.tool "
               "FROM m JOIN rec r ON r.id=m.rec_id ORDER BY m.ts DESC, r.id DESC")
        return con.execute(sql, cand_args + extra_args + [limit]).fetchall()
