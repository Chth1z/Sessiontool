"""各解析、渲染与统计模块共用的零依赖基础工具（单一事实来源）。"""
import contextlib
import functools
import json
import os
import re
import sqlite3
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import pathname2url

HINT_KEYS = ('description', 'file_path', 'command', 'cmd', 'pattern', 'query', 'url', 'skill', 'prompt', 'path')
UUID_RE = re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I)


def norm_plan_status(raw):
    """统一三家计划/任务工具的状态枚举：done / in_progress / failed / pending。"""
    s = str(raw or '').strip().lower()
    if s in ('done', 'completed', 'complete', 'finished', 'skipped', 'succeeded', 'resolved'):
        return 'done'
    if s in ('in_progress', 'in-progress', 'active', 'running', 'doing', 'working', 'started'):
        return 'in_progress'
    if s in ('failed', 'error', 'cancelled', 'canceled', 'blocked', 'aborted'):
        return 'failed'
    return 'pending'


def url_domain(url):
    """提取 URL 的简短域名（去掉 www. 前缀），无效返回空串。"""
    if not isinstance(url, str) or not url.strip():
        return ''
    try:
        host = (urlsplit(url.strip()).netloc or '').strip().lower()
    except ValueError:
        return ''
    if ':' in host and not host.startswith('['):
        host = host.split(':', 1)[0]
    return host[4:] if host.startswith('www.') else host


def tool_search_text(inp, limit=2000):
    """深度优先提取工具入参的前 limit 字符可检索文本：在拷贝超长字符串前就地切片并早停，免除大文件 JSON 序列化开销。"""
    if inp is None:
        return ''
    if isinstance(inp, str):
        return inp[:limit]
    parts, total = [], 0
    stack = [inp]
    while stack and total < limit:
        cur = stack.pop()
        if isinstance(cur, dict):
            items = list(cur.items())
            for k, v in reversed(items):
                stack.append(v)
                stack.append(str(k))
        elif isinstance(cur, (list, tuple)):
            for v in reversed(cur):
                stack.append(v)
        elif cur is not None:
            s = cur if isinstance(cur, str) else str(cur)
            if s:
                chunk = s[:limit - total]
                parts.append(chunk)
                total += len(chunk) + 1
    return ' '.join(parts)[:limit]


def compact_line(s, lim=120):
    """压成单行并截断，用于工具调用提示与摘要。"""
    return ' '.join(str(s).split())[:lim].rstrip()


def esc_html(s, quote=True):
    """快速 HTML 转义：绝大多数不含特殊字符的字符串零分配直接返回。"""
    if type(s) is not str:
        s = str(s)
    if '&' in s:
        s = s.replace('&', '&amp;')
    if '<' in s:
        s = s.replace('<', '&lt;')
    if '>' in s:
        s = s.replace('>', '&gt;')
    if quote:
        if '"' in s:
            s = s.replace('"', '&quot;')
        if "'" in s:
            s = s.replace("'", '&#x27;')
    return s


def load_json_dict(raw):
    """把索引里存的 JSON 对象字符串解成 dict，空或损坏时安全回退为空字典。"""
    if not raw:
        return {}
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def file_stamp(path):
    """返回文件状态指纹 (mtime_ns, size)，文件不存在或不可访问时返回 None。"""
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def tool_hint(inp):
    if not isinstance(inp, dict):
        return ''
    for k in HINT_KEYS:
        if inp.get(k):
            # 路径要完整保留（用来汇总改过的文件），其余只是一行提示
            return str(inp[k]).replace('\n', ' ')[:400 if k in ('file_path', 'path') else 120]
    return ''


def flatten_result(content):
    """tool_result 的 content → (文字, 图片所在的下标列表)。"""
    if isinstance(content, str):
        return content, []
    texts, images = [], []
    for j, b in enumerate(content if isinstance(content, list) else []):
        if not isinstance(b, dict):
            continue
        if b.get('type') == 'text':
            texts.append(b.get('text') or '')
        elif b.get('type') == 'image':
            images.append(j)
    return '\n'.join(texts), images


def is_base64_image(block):
    src = block.get('source') or {}
    return src.get('type') == 'base64' and isinstance(src.get('data'), str)


@functools.lru_cache(maxsize=131072)
def parse_iso_local(iso):
    """ISO-8601 时间字符串 → 本地时区 datetime；无效返回 None。带容量受控缓存，避免统计与渲染重复解析。"""
    if not iso or not isinstance(iso, str):
        return None
    try:
        s = (iso[:-1] + '+00:00') if iso[-1] == 'Z' else iso
        return datetime.fromisoformat(s).astimezone()
    except (AttributeError, ValueError):
        return None


@contextlib.contextmanager
def readonly_sqlite(path, timeout=1):
    """以只读方式打开外部应用维护的 SQLite 数据库。"""
    con = sqlite3.connect('file:%s?mode=ro' % pathname2url(path), uri=True, timeout=timeout)
    try:
        yield con
    finally:
        con.close()
