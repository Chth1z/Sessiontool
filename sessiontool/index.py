"""把 .jsonl 会话记录增量解析进 SQLite 索引。

记录文件只会追加，所以索引记住每个文件读到的位置，下次只读新增的部分。
索引里只存文字和位置；图片、工具的完整输入输出留在原文件里，用到时按偏移量取。
每次回复的 token 用量、额度快照与搜索正文分表存放，rec 表保持紧凑；全文搜索在支持 FTS5 trigram 时直接走倒排索引。
各来源的格式解析委托给 providers（claude / codex / gemini），本模块只负责存储与增量调度。
"""
import concurrent.futures
import concurrent.futures.process
import contextlib
import hashlib
import json
import os
import sqlite3
import sys
import threading

from . import providers
from .util import file_stamp, load_json_dict

SCHEMA = 22
BULK_MIN_FILES = 16
BULK_MIN_BYTES = 8 * 1024 * 1024

DDL_TABLES = (
    "CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT UNIQUE, src TEXT, cli TEXT, size INT, mtime INT, off INT, guard TEXT, "
    "title TEXT, cwd TEXT, email TEXT, org TEXT, ctx TEXT)",
    "CREATE TABLE rec(id INTEGER PRIMARY KEY, file INT, off INT, uuid TEXT, parent TEXT, ts TEXT, sid TEXT, kind TEXT, data TEXT)",
    "CREATE TABLE search_text(rec_id INTEGER PRIMARY KEY, file INT, ts TEXT, text TEXT)",
    "CREATE TABLE search_tool(rec_id INTEGER PRIMARY KEY, file INT, ts TEXT, tool TEXT)",
    "CREATE TABLE usage(file INT, off INT, mid TEXT, ts TEXT, sid TEXT, model TEXT, effort TEXT, speed TEXT, "
    "inp INT, out INT, cr INT, cw5 INT, cw1h INT, web INT, think INT)",
    "CREATE TABLE quota(file INT, ts TEXT, src TEXT, acct TEXT, fh REAL, sd REAL, extra TEXT)",
    "CREATE TABLE sess_cache(id TEXT PRIMARY KEY, isig TEXT, sig TEXT, psig TEXT, data TEXT)",
    "CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)",
)
DDL_INDEXES = (
    ('rec_file', 'CREATE INDEX IF NOT EXISTS rec_file ON rec(file, off)'),
    ('search_text_file', 'CREATE INDEX IF NOT EXISTS search_text_file ON search_text(file)'),
    ('search_text_ts', 'CREATE INDEX IF NOT EXISTS search_text_ts ON search_text(ts DESC, rec_id DESC)'),
    ('search_tool_file', 'CREATE INDEX IF NOT EXISTS search_tool_file ON search_tool(file)'),
    ('usage_file', 'CREATE INDEX IF NOT EXISTS usage_file ON usage(file)'),
    ('usage_mid', 'CREATE INDEX IF NOT EXISTS usage_mid ON usage(mid)'),
    ('quota_file', 'CREATE INDEX IF NOT EXISTS quota_file ON quota(file)'),
)
FTS_TABLE = "CREATE VIRTUAL TABLE search_fts USING fts5(text, content='search_text', content_rowid='rec_id', tokenize='trigram', detail='none')"
FTS_PG_STMT = "INSERT INTO search_fts(search_fts, rank) VALUES('pgsz', 16384)"
FTS_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS search_text_ai AFTER INSERT ON search_text BEGIN "
    "INSERT INTO search_fts(rowid, text) VALUES (new.rec_id, new.text); END",
    "CREATE TRIGGER IF NOT EXISTS search_text_ad AFTER DELETE ON search_text BEGIN "
    "INSERT INTO search_fts(search_fts, rowid, text) VALUES('delete', old.rec_id, old.text); END",
)
FTS_STMTS = (FTS_TABLE,) + FTS_TRIGGERS


def _fts_term_grams(term):
    """将 >=3 字符搜索词拆为至多 4 个等距 3-gram 精确词元：兼容 FTS5 detail=none（禁用短语位置表），配合外层 LIKE 保证 100% 精确等价。"""
    s = term.lower()
    n = len(s)
    if n < 3 or '\x00' in s:
        return ()
    if n == 3:
        grams = (s,)
    else:
        m = n - 3
        starts = range(m + 1) if m <= 3 else sorted({0, m // 3, (m * 2) // 3, m})
        grams = tuple(dict.fromkeys(s[i:i + 3] for i in starts))
    return tuple('"' + g.replace('"', '""') + '"' for g in grams)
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


def _file_guard(path, off):
    """已读部分末尾的指纹，用来确认文件确实只是被追加。"""
    if off <= 0:
        return ''
    with open(path, 'rb') as f:
        f.seek(max(0, off - 256))
        return hashlib.sha1(f.read(min(off, 256))).hexdigest()


def _parse_file_chunk(fid, path, src, cli, start, ctx, meta, last_ts, is_subagent=False):
    """解析单个记录文件 [start, EOF) 区间，返回与全局行号无关的局部批次结果（供增量同步与多进程冷建共用）。"""
    prov = providers.get(src)
    init_ctx = getattr(prov.module, 'init_ctx', None)
    if init_ctx:
        init_ctx(ctx, cli)
    init_file_ctx = getattr(prov.module, 'init_file_ctx', None)
    if init_file_ctx:
        init_file_ctx(ctx, path)
    extra = _LazyExtra(prov, path) if getattr(prov.module, 'load_extra', None) else None
    sidechain = is_subagent or prov.is_agent_file(path)
    raw_rows, raw_stexts, raw_stools, uses, quotas = [], [], [], [], []
    off = start
    local_idx = 0

    def add_row(uuid, parent, ts, sid, kind, data, text, tool):
        nonlocal local_idx
        idx = local_idx
        local_idx += 1
        raw_rows.append((idx, fid, off, uuid, parent, ts, sid, kind,
                         json.dumps(data, ensure_ascii=False, separators=(',', ':')) if data is not None else None))
        if not (sidechain or ctx.get('source') == 'subagent') and kind in SEARCH_KINDS and not (isinstance(data, dict) and data.get('meta')):
            if text:
                raw_stexts.append((idx, fid, ts, text))
            if tool:
                raw_stools.append((idx, fid, ts, tool))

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
    skip_bytes = getattr(prov.module, 'skip_line_bytes', None)
    ts_key = getattr(prov.module, 'TS_KEY', 'timestamp')
    json_loads = json.loads
    with open(path, 'rb') as f:
        if start:
            f.seek(start)
        while True:
            line = f.readline()
            if not line:
                break
            if skip_bytes and line.endswith(b'\n') and skip_bytes(line):
                off += len(line)
                continue
            try:
                d = json_loads(line)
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
    prov.module.finalize_meta(ctx, meta, last_ts)
    guard = _file_guard(path, off)
    ctx_json = json.dumps(ctx, ensure_ascii=False, separators=(',', ':')) if ctx else None
    return off, guard, meta, ctx_json, raw_rows, raw_stexts, raw_stools, uses, quotas


def _worker_parse_batch(batch):
    """顶层可序列化多进程工作函数：批量解析一组文件并返回可直接入库的元组。"""
    out = []
    for fid, path, src, fsize, fmtime, is_sub in batch:
        prov = providers.get(src)
        cli = prov.file_cli(path)
        meta = {'title': None, 'cwd': None, 'email': None, 'org': None}
        ctx = {}
        off, guard, meta, ctx_json, raw_rows, raw_stexts, raw_stools, uses, quotas = _parse_file_chunk(
            fid, path, src, cli, 0, ctx, meta, '', is_subagent=is_sub)
        file_row = (fid, path, src, cli, fsize, fmtime, off, guard,
                    meta['title'], meta['cwd'], meta['email'], meta['org'], ctx_json)
        out.append((fid, path, fsize, file_row, raw_rows, raw_stexts, raw_stools, uses, quotas))
    return out


def _can_use_process_pool():
    """仅当主模块具备可被 Windows spawn 安全重导入的模块名或真实脚本路径时启用多进程池，避免 REPL / stdin / notebook 报错。"""
    main_mod = sys.modules.get('__main__')
    spec = getattr(main_mod, '__spec__', None)
    if spec is not None and getattr(spec, 'name', None):
        return True
    main_file = getattr(main_mod, '__file__', None)
    return bool(isinstance(main_file, str) and main_file and not main_file.startswith('<') and os.path.isfile(main_file))


def _build_lpt_batches(tasks):
    """按文件体积降序（LPT）切分并行任务包：大文件独占任务包防长尾拖慢，小文件打包摊薄 IPC 开销。"""
    ordered = sorted(tasks, key=lambda x: x[3], reverse=True)
    batches, cur, cur_bytes = [], [], 0
    for item in ordered:
        fsize = item[3]
        if fsize >= 4 * 1024 * 1024:
            batches.append([item])
        else:
            cur.append(item)
            cur_bytes += fsize
            if len(cur) >= 24 or cur_bytes >= 8 * 1024 * 1024:
                batches.append(cur)
                cur, cur_bytes = [], 0
    if cur:
        batches.append(cur)
    return batches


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
            for stmt in DDL_TABLES:
                con.execute(stmt)
            for _name, stmt in DDL_INDEXES:
                con.execute(stmt)
            self.has_fts = False
            try:
                con.execute(FTS_TABLE)
                with contextlib.suppress(sqlite3.OperationalError):
                    con.execute(FTS_PG_STMT)
                for stmt in FTS_TRIGGERS:
                    con.execute(stmt)
                self.has_fts = True
            except sqlite3.OperationalError:
                self.has_fts = False
            con.execute("INSERT INTO meta VALUES('schema', ?)", (str(SCHEMA),))
            con.execute("INSERT INTO meta VALUES('fts', ?)", ('1' if self.has_fts else '0',))
        # 升级或重建后切换至 16KB 大页（消除长记录行的溢出页链表碎片）、启用增量回收并恢复 WAL
        with contextlib.suppress(sqlite3.OperationalError):
            con.execute('PRAGMA journal_mode=DELETE')
            con.execute('PRAGMA page_size=16384')
            con.execute('PRAGMA auto_vacuum=INCREMENTAL')
            con.execute('VACUUM')
            con.execute('PRAGMA journal_mode=WAL')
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
            con.execute('PRAGMA page_size=16384')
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

    _guard = staticmethod(_file_guard)

    def _load_stamps(self, con):
        return {r['path']: (r['id'], r['size'], r['mtime'], r['off'])
                for r in con.execute('SELECT id, path, size, mtime, off FROM files')}

    def _subagent_paths(self, disk):
        """识别父会话确定存在于磁盘上的 Codex / Gemini 子代理路径，免除向永不检索的子代理行写入全文索引表。"""
        by_src = {'codex': {}, 'gemini': {}}
        for p, src, _sz, _mt in disk:
            if src in by_src:
                by_src[src].setdefault(providers.get(src).file_cli(p), []).append(p)
        subs = set()
        if by_src['codex']:
            cx_clis = set(by_src['codex'])
            for tid, row in self.sources.codex_threads().items():
                pid = (row or {}).get('_parent')
                if pid and pid != tid and pid in cx_clis:
                    subs.update(by_src['codex'].get(tid, ()))
        if by_src['gemini']:
            gm_clis = set(by_src['gemini'])
            for cid, row in self.sources.gemini_summaries().items():
                pid = (row or {}).get('parent_conversation_id')
                if pid and pid != cid and pid in gm_clis:
                    subs.update(by_src['gemini'].get(cid, ()))
            for rcid, sw in self.sources.gemini_swarms().items():
                if rcid in gm_clis:
                    for minfo in (sw.get('members') or {}).values():
                        mcid = minfo.get('cid')
                        if mcid and mcid != rcid:
                            subs.update(by_src['gemini'].get(mcid, ()))
        return subs

    def _bulk_cold_sync(self, con, todo, progress=None, sub_paths=frozenset()):
        """空库全量冷构建快速路径：多进程解析与 SQLite 批量入库流水线并行 + 延迟建二级索引与 FTS5 一次性 rebuild。"""
        total_files = len(todo)
        total_bytes = sum(fsize for _p, _src, fsize, _fmtime, _k in todo)
        tasks = [(fid, p, src, fsize, fmtime, p in sub_paths) for fid, (p, src, fsize, fmtime, _k) in enumerate(todo, 1)]
        batches = _build_lpt_batches(tasks)
        usage_sql = 'INSERT INTO usage(file,off,%s) VALUES(?,?%s)' % (','.join(USAGE_COLS), ',?' * len(USAGE_COLS))

        # 空库冷建且无外部并发连接时临时切至 MEMORY 日志与大页缓存，免除 1GB+ 的 WAL 双写开销；结束后严格恢复 WAL
        switched_journal = False
        con.execute('PRAGMA synchronous=OFF')
        con.execute('PRAGMA cache_size=-262144')
        with contextlib.suppress(sqlite3.OperationalError):
            con.execute('PRAGMA locking_mode=EXCLUSIVE')
            jmode = (con.execute('PRAGMA journal_mode=MEMORY').fetchone() or ('',))[0]
            switched_journal = str(jmode).lower() == 'memory'

        try:
            # 先在独立短事务中擦除 schema 标记：即便在 MEMORY/synchronous=OFF 期间遭遇硬杀进程，下次启动也会可靠识别并重建
            with _write_tx(con):
                con.execute("DELETE FROM meta WHERE k='schema'")
            with _write_tx(con):
                con.execute('DROP TRIGGER IF EXISTS search_text_ai')
                con.execute('DROP TRIGGER IF EXISTS search_text_ad')
                for idx_name, _stmt in DDL_INDEXES:
                    con.execute('DROP INDEX IF EXISTS ' + idx_name)

                f_rows, r_rows, st_rows, tl_rows, u_rows, q_rows = [], [], [], [], [], []
                next_id = 1
                done_files = 0

                def flush_bulk():
                    if f_rows:
                        con.executemany(
                            'INSERT INTO files(id,path,src,cli,size,mtime,off,guard,title,cwd,email,org,ctx) '
                            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', f_rows)
                        del f_rows[:]
                    if r_rows:
                        con.executemany('INSERT INTO rec(id,file,off,uuid,parent,ts,sid,kind,data) VALUES(?,?,?,?,?,?,?,?,?)', r_rows)
                        del r_rows[:]
                    if st_rows:
                        con.executemany('INSERT INTO search_text(rec_id,file,ts,text) VALUES(?,?,?,?)', st_rows)
                        del st_rows[:]
                    if tl_rows:
                        con.executemany('INSERT INTO search_tool(rec_id,file,ts,tool) VALUES(?,?,?,?)', tl_rows)
                        del tl_rows[:]
                    if u_rows:
                        con.executemany(usage_sql, u_rows)
                        del u_rows[:]
                    if q_rows:
                        con.executemany('INSERT INTO quota(file,ts,src,acct,fh,sd,extra) VALUES(?,?,?,?,?,?,?)', q_rows)
                        del q_rows[:]

                def ingest_item(item):
                    nonlocal next_id, done_files
                    _fid, p, fsize, file_row, raw_rows, raw_stexts, raw_stools, uses, quotas = item
                    base = next_id
                    next_id += len(raw_rows)
                    f_rows.append(file_row)
                    if raw_rows:
                        r_rows.extend((base + lidx, rf, roff, ruuid, rpar, rts, rsid, rkind, rdata)
                                      for lidx, rf, roff, ruuid, rpar, rts, rsid, rkind, rdata in raw_rows)
                    if raw_stexts:
                        st_rows.extend((base + lidx, sf, sts, stxt) for lidx, sf, sts, stxt in raw_stexts)
                    if raw_stools:
                        tl_rows.extend((base + lidx, tf, tts, ttool) for lidx, tf, tts, ttool in raw_stools)
                    if uses:
                        u_rows.extend(uses)
                    if quotas:
                        q_rows.extend(quotas)
                    if len(r_rows) + len(u_rows) >= 20000:
                        flush_bulk()
                    done_files += 1
                    if progress:
                        progress(done_files, total_files, p, fsize)

                use_pool = (total_bytes >= 8 * 1024 * 1024 and len(batches) >= 2
                            and (os.cpu_count() or 1) >= 2 and _can_use_process_pool())
                if use_pool:
                    workers = min(os.cpu_count() or 4, 12, len(batches))
                    done_fids = set()
                    try:
                        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
                            futs = [pool.submit(_worker_parse_batch, b) for b in batches]
                            for fut in concurrent.futures.as_completed(futs):
                                for item in fut.result():
                                    done_fids.add(item[0])
                                    ingest_item(item)
                    except (OSError, RuntimeError, concurrent.futures.process.BrokenProcessPool):
                        for b in batches:
                            rem = [x for x in b if x[0] not in done_fids]
                            if rem:
                                for item in _worker_parse_batch(rem):
                                    done_fids.add(item[0])
                                    ingest_item(item)
                else:
                    for b in batches:
                        for item in _worker_parse_batch(b):
                            ingest_item(item)
                flush_bulk()

                for _name, stmt in DDL_INDEXES:
                    con.execute(stmt)
                if self.has_fts:
                    con.execute("INSERT INTO search_fts(search_fts) VALUES('rebuild')")
                    for stmt in FTS_TRIGGERS:
                        con.execute(stmt)
                con.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (str(SCHEMA),))
        finally:
            with contextlib.suppress(sqlite3.Error):
                if switched_journal:
                    con.execute('PRAGMA locking_mode=NORMAL')
                    con.execute('PRAGMA journal_mode=WAL')
                else:
                    con.execute('PRAGMA locking_mode=NORMAL')
                    con.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone()
                con.execute('PRAGMA synchronous=NORMAL')
                con.execute('PRAGMA cache_size=-32000')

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

            if not stamps and len(disk) >= BULK_MIN_FILES and sum(sz for _p, _s, sz, _m in disk) >= BULK_MIN_BYTES:
                sub_paths = self._subagent_paths(disk)
                todo = [(p, src, fsize, fmtime, None) for p, src, fsize, fmtime in disk]
                self._bulk_cold_sync(con, todo, progress, sub_paths=sub_paths)
                self._stamps = self._load_stamps(con)
                self._db_stamp = self._cur_db_stamp()
                self.epoch += 1
                return len(todo)

            freed = False
            n_changed = 0
            sub_paths = None
            with _write_tx(con):
                known = {r['path']: r for r in con.execute('SELECT * FROM files')}
                todo = []
                for p, src, fsize, fmtime in disk:
                    k = known.pop(p, None)
                    if not k or k['size'] != fsize or k['mtime'] != fmtime:
                        todo.append((p, src, fsize, fmtime, k))
                n_changed = len(todo) + len(known)
                if n_changed:
                    if todo:
                        sub_paths = self._subagent_paths(disk)
                    next_id = con.execute('SELECT COALESCE(MAX(id), 0) FROM rec').fetchone()[0] + 1
                    for i, (p, src, fsize, fmtime, k) in enumerate(todo, 1):
                        if progress:
                            progress(i, len(todo), p, fsize - (k['off'] if k else 0))
                        next_id, did_reset = self._parse(con, p, src, fsize, fmtime, k, next_id,
                                                         is_subagent=(p in sub_paths))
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

    def _parse(self, con, path, src, fsize, fmtime, known, next_id, is_subagent=False):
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
        last_ts = ctx.get('ts', '')
        if not last_ts and known and start:
            row = con.execute('SELECT ts FROM rec WHERE file=? ORDER BY off DESC LIMIT 1', (fid,)).fetchone()
            last_ts = row[0] if row else ''
        off, guard, meta, ctx_json, raw_rows, raw_stexts, raw_stools, uses, quotas = _parse_file_chunk(
            fid, path, src, cli, start, ctx, meta, last_ts, is_subagent=is_subagent)
        base = next_id
        next_id += len(raw_rows)
        if raw_rows:
            rows = [(base + lidx, rf, roff, ruuid, rpar, rts, rsid, rkind, rdata)
                    for lidx, rf, roff, ruuid, rpar, rts, rsid, rkind, rdata in raw_rows]
            con.executemany('INSERT INTO rec(id,file,off,uuid,parent,ts,sid,kind,data) VALUES(?,?,?,?,?,?,?,?,?)', rows)
        if raw_stexts:
            s_texts = [(base + lidx, sf, sts, stxt) for lidx, sf, sts, stxt in raw_stexts]
            con.executemany('INSERT INTO search_text(rec_id,file,ts,text) VALUES(?,?,?,?)', s_texts)
        if raw_stools:
            s_tools = [(base + lidx, tf, tts, ttool) for lidx, tf, tts, ttool in raw_stools]
            con.executemany('INSERT INTO search_tool(rec_id,file,ts,tool) VALUES(?,?,?,?)', s_tools)
        if uses:
            con.executemany('INSERT INTO usage(file,off,%s) VALUES(?,?%s)' % (','.join(USAGE_COLS), ',?' * len(USAGE_COLS)), uses)
        if quotas:
            con.executemany('INSERT INTO quota(file,ts,src,acct,fh,sd,extra) VALUES(?,?,?,?,?,?,?)', quotas)
        con.execute('UPDATE files SET size=?, mtime=?, off=?, guard=?, title=?, cwd=?, email=?, org=?, ctx=? WHERE id=?',
                    (fsize, fmtime, off, guard, meta['title'], meta['cwd'],
                     meta['email'], meta['org'], ctx_json, fid))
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

    def collab_events(self, files):
        """仅读取含子代理派生或对等通信标记的记录行（SQLite C 层过滤掉 99.7% 普通行，免除大规模子代理全量装配）。"""
        if not files:
            return []
        where = ','.join('%d' % int(f) for f in files)
        sql = (
            'SELECT file, off, ts, kind, data FROM rec WHERE file IN (' + where + ") "
            "AND kind IN ('user','assistant') "
            'AND (data LIKE \'%"rel":%\' OR data LIKE \'%"has_ag":1%\' OR data LIKE \'%"origin":"peer"%\') '
            'ORDER BY file, off'
        )
        return self.con().execute(sql).fetchall()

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
            fts_grams = list(dict.fromkeys(g for t in terms if len(t) >= 3 for g in _fts_term_grams(t)))
            conds = ["st.text LIKE ? ESCAPE '\\'" for _ in terms]
            args = [esc_like(t) for t in terms]
            if self.has_fts and fts_grams:
                match = ' '.join(fts_grams)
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
        t0_grams = _fts_term_grams(t0) if self.has_fts and len(t0) >= 3 else ()
        if t0_grams:
            text_q = ("SELECT st.rec_id, st.ts FROM search_fts fts JOIN search_text st ON st.rec_id=fts.rowid "
                      "WHERE search_fts MATCH ? AND st.text LIKE ? ESCAPE '\\'" + f_sub_and)
            cand_args += [' '.join(t0_grams), lk0]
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
