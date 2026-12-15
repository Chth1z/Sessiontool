"""条目 → HTML / Markdown。

两种页面：服务模式（工具详情和图片按需向本地服务要），以及独立文件模式（导出用，所有内容内嵌）。
"""
import bisect
import collections
import gzip
import hashlib
import json
import os
import re
import zlib
from datetime import datetime
from urllib.parse import quote

from . import providers
from .markdown import cells, inline, md
from .pricing import model_name
from .util import compact_line, esc_html as esc, file_stamp, parse_iso_local as local

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
WEEK = '一二三四五六日'
PAGE_SCRIPTS = {
    'session': ('core.js', 'info.js', 'session.js'),
    'index': ('core.js', 'info.js', 'index.js'),
    'stats': ('core.js', 'stats.js'),
}

# ---------- 小工具 ----------


def fmt(iso, f='%Y-%m-%d %H:%M'):
    t = local(iso)
    return t.strftime(f) if t else ''


def when(iso, now=None):
    """列表里用的简短时间：今天只写时刻，昨天写“昨天”，再早写日期。"""
    t = local(iso)
    if not t:
        return ''
    now = now or datetime.now().astimezone()
    days = (now.date() - t.date()).days
    if days == 0:
        return t.strftime('%H:%M')
    if days == 1:
        return '昨天 ' + t.strftime('%H:%M')
    return t.strftime('%m-%d %H:%M' if t.year == now.year else '%Y-%m-%d')


def bucket(iso, now=None):
    t = local(iso)
    if not t:
        return '更早'
    now = now or datetime.now().astimezone()
    days = (now.date() - t.date()).days
    if days <= 0:
        return '今天'
    if days == 1:
        return '昨天'
    if days < 7:
        return '近 7 天'
    return '%d 月' % t.month if t.year == now.year else '%d 年 %d 月' % (t.year, t.month)


def bytes_fmt(n):
    n = n or 0
    if n < 1024:
        return '%d B' % n
    if n < 1048576:
        return ('%.1f KB' if n < 10240 else '%.0f KB') % (n / 1024)
    if n < 1073741824:
        return '%.1f MB' % (n / 1048576)
    return '%.1f GB' % (n / 1073741824)


size = bytes_fmt


def tokens(n):
    return '%.0fk' % (n / 1000.0) if isinstance(n, (int, float)) else '?'


def num(n):
    """与前端 ST.compact(n) 对齐：1234 → 1234，12345 → 12.3k，123456 → 123k，1234567 → 1.23M，12345678 → 12.3M。"""
    n = n or 0
    if n >= 1e9:
        return '%.2fB' % (n / 1e9)
    if n >= 1e6:
        return ('%.1fM' if n >= 1e7 else '%.2fM') % (n / 1e6)
    if n >= 1e4:
        return ('%.0fk' if n >= 1e5 else '%.1fk') % (n / 1e3)
    return str(n)


def money(x):
    """按 API 价格估算的美元数：$0.004、$1.23、$1,234.56。"""
    if x is None:
        return '—'
    if 0 < x < 0.01:
        return '$%.3f' % x
    return '$%s' % format(x, ',.2f')


def acct_chip(a, cls='acct'):
    """账号的小标签：邮箱 @ 前面那段，悬停看完整邮箱。颜色由邮箱决定，同一个账号到处一个颜色。"""
    if not a:
        return ''
    tip = '账号：' + (a['email'] or a['name']) + ('\nmulti-claude 配置：' + a['profile'] if a.get('profile') else '')
    return '<span class="%s" style="--h:%d" title="%s"><i></i>%s</span>' % (cls, hue(a['email'] or a['key']), esc(tip), esc(a['name']))


def looks_like_path(s):
    if not s or '\n' in s:
        return False
    c0 = s[0]
    if c0 == '/':
        return True
    if len(s) >= 2:
        c1 = s[1]
        if c0 == '~' and c1 in '\\/':
            return True
        if c1 == ':' and len(s) >= 3 and s[2] in '\\/' and (('A' <= c0 <= 'Z') or ('a' <= c0 <= 'z')):
            return True
    return False


def _shorten_path(path, cwd_prefix, cwd_cut, keep=64):
    if cwd_prefix and path.replace('/', '\\').rstrip('\\').lower().startswith(cwd_prefix):
        path = path[cwd_cut:]
    return path if len(path) <= keep else '…' + path[-keep:]


def short_path(path, cwd='', keep=64):
    """长路径只留有辨识度的部分：在项目内的写相对路径，否则留末尾。"""
    prefix = (cwd.replace('/', '\\').rstrip('\\').lower() + '\\') if cwd else ''
    return _shorten_path(path, prefix, len(cwd.rstrip('\\/')) + 1 if cwd else 0, keep)


def preview(text):
    """列表里的一行摘要：@"C:\\很长\\的路径\\文件.doc" 只留文件名。"""
    text = re.sub(r'@"([^"]+)"', lambda m: '@' + re.split(r'[\\/]', m.group(1).rstrip('\\/'))[-1], text)
    return re.sub(r'\s+', ' ', text).strip()


def hue(name):
    return zlib.crc32(name.encode('utf-8')) % 360


_STATIC_CACHE = {}


def static_asset(name):
    """统一的静态资源缓存：按 (mtime_ns, size) 返回 (raw_bytes, gz_bytes, etag, text_or_None)。"""
    path = os.path.join(STATIC, name)
    stamp = file_stamp(path)
    hit = _STATIC_CACHE.get(name)
    if hit and hit[0] == stamp:
        return hit[1]
    with open(path, 'rb') as f:
        raw = f.read()
    gz = gzip.compress(raw, compresslevel=6) if len(raw) >= 512 else None
    etag = '"%s"' % hashlib.sha1(raw).hexdigest()[:16]
    val = [raw, gz, etag, None]
    _STATIC_CACHE[name] = (stamp, val)
    return val


def static_text(name):
    val = static_asset(name)
    if val[3] is None:
        val[3] = val[0].decode('utf-8')
    return val[3]


def head(title, standalone):
    """主题脚本放在 head 里同步执行，免得深色模式下先闪一下白底。"""
    if standalone:
        assets = '<style>' + static_text('app.css') + '</style><script>' + static_text('theme.js') + '</script>'
    else:
        assets = ('<link rel="icon" href="/static/icon.svg"><link rel="stylesheet" href="/static/app.css">'
                  '<script src="/static/theme.js"></script>')
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>' + esc(title) + '</title>'
            + assets + '</head>')


def scripts(page, standalone=False):
    files = PAGE_SCRIPTS.get(page, PAGE_SCRIPTS['session'])
    if standalone:
        return ''.join('<script>' + static_text(f) + '</script>' for f in files)
    return ''.join('<script src="/static/%s"></script>' % f for f in files)


def src_badge(src, extra=''):
    p = providers.get(src)
    cls = ('badge ' + (p.cls or 'cl') + (' ' + extra if extra else '')).strip()
    return '<span class="%s">%s</span>' % (cls, esc(p.name))


def count_attrs(counter):
    return ''.join(' data-%s="%d"' % (p.attr, counter[p.key]) for p in providers.PROVIDERS.values())

# ---------- 图标 ----------

# 24×24 的线条图标，放进页面里的一张雪碧图；服务端和页面脚本都用 <use href="#i-名字"> 引用
ICONS = {
    'refresh': '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',
    'info': '<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 7.6v.4"/>',
    'copy': '<rect x="8.5" y="8.5" width="12" height="12" rx="2"/><path d="M15.5 8.5v-3a2 2 0 0 0-2-2h-8a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h3"/>',
    'check': '<path d="M5 12.5l4.5 4.5L19 7"/>',
    'sun': '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4l1.4-1.4M18 6l1.4-1.4"/>',
    'moon': '<path d="M20 14.2A8 8 0 0 1 9.8 4a7.5 7.5 0 1 0 10.2 10.2z"/>',
    'auto': '<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 0 0 18z" fill="currentColor" stroke="none"/>',
    'more': '<path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="2.8"/>',
    'open': '<path d="M14 4h6v6"/><path d="M20 4l-8.5 8.5"/><path d="M19 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h4"/>',
    'x': '<path d="M6 6l12 12M18 6L6 18"/>',
    'up': '<path d="M12 19V5M6 11l6-6 6 6"/>',
    'down': '<path d="M12 5v14M6 13l6 6 6-6"/>',
    'back': '<path d="M19 12H5M11 6l-6 6 6 6"/>',
    'left': '<path d="M15 5l-7 7 7 7"/>',
    'right': '<path d="M9 5l7 7-7 7"/>',
    'search': '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
    'keys': '<rect x="3" y="6" width="18" height="12" rx="2.5"/><path d="M7 10h.01M11 10h.01M15 10h.01M8 14h8" stroke-width="2.2"/>',
    'list': '<path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01" stroke-width="2"/>',
    'agents': '<circle cx="9" cy="7.5" r="3"/><path d="M3.5 19c0-2.9 2.5-5 5.5-5s5.5 2.1 5.5 5"/>'
              '<circle cx="17" cy="9" r="2.4"/><path d="M16 14.3c2.5.3 4.5 2 4.5 4.7"/>',
    'swarm': '<circle cx="12" cy="5.5" r="2.5"/><circle cx="6" cy="17.5" r="2.5"/><circle cx="18" cy="17.5" r="2.5"/>'
             '<path d="M10.8 7.7l-3.6 7.6M13.2 7.7l3.6 7.6M8.5 17.5h7"/>',
    'panel': '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M15 4.5v15"/>',
    'table': '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M3.5 10h17M3.5 15h17M10 10v9.5"/>',
    'sort': '<path d="M7 4v16M7 20l-3.5-3.5M7 20l3.5-3.5M17 20V4M17 4l-3.5 3.5M17 4l3.5 3.5"/>',
    'chev': '<path d="M6 9l6 6 6-6"/>',
}
SPRITE = ('<svg xmlns="http://www.w3.org/2000/svg" style="display:none">'
          + ''.join('<symbol id="i-%s" viewBox="0 0 24 24">%s</symbol>' % kv for kv in ICONS.items()) + '</svg>')


def icon(name):
    return '<svg class="ic" aria-hidden="true"><use href="#i-%s"/></svg>' % name


def ibutton(name, title, attrs=''):
    """只有图标的按钮；文字说明放在 title 和 aria-label 里。"""
    return '<button type="button" class="ib" title="%s" aria-label="%s"%s>%s</button>' % (title, title, attrs, icon(name))


THEME_BUTTON = '<button type="button" class="ib" id="theme" title="切换浅色 / 深色 / 跟随系统" aria-label="切换主题"></button>'
IMAGE_EXT = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
MINOR = ('stop', 'auto', 'notice', 'note', 'compact', 'cmd', 'summary', 'think')
CHUNK_BYTES = 500_000   # 超过 500KB HTML 或 60 块的会话启用窗口化分块加载（离线导出永不启用）
CHUNK_BLOCKS = 60
INIT_BUDGET = 260_000
INIT_MIN = 8
INIT_MAX = 24


def keyed(block, extra=''):
    """给顶层的块打上内容指纹 → (块, 指纹)。页面更新时只替换指纹变了的块，其余块的展开状态和已加载的内容都不动。"""
    k = '%08x' % (zlib.crc32(block.encode('utf-8')) & 0xffffffff)
    return block.replace('>', ' data-k="%s"%s>' % (k, extra), 1), k


def _est_block_height(block):
    if block.startswith('<div class="day"') or block.startswith('<div class="forkline"'):
        return 56
    if block.startswith('<details class="fold branch"'):
        return 64
    return max(180, min(2400, 140 + len(block) // 90))


def slot_html(bi, key, anchor, est_h):
    """窗口化分块模式下未挂载块的轻量占位节点（保留 data-k 指纹与 data-a 提问锚点）。"""
    a = ' data-a="%s"' % anchor if anchor else ''
    return '<div class="slot" data-k="%s" data-bi="%d"%s data-h="%d" style="min-height:%dpx"></div>' % (
        key, bi, a, est_h, est_h)


def duration(a, b):
    ta, tb = local(a), local(b)
    if not ta or not tb or tb < ta:
        return ''
    m = int((tb - ta).total_seconds() // 60)
    if m < 1:
        return '不到 1 分钟'
    if m < 60:
        return '%d 分钟' % m
    return '%d 小时 %d 分' % divmod(m, 60) if m % 60 else '%d 小时' % (m // 60)


def split_turns(items):
    """条目 → 轮次。一轮 = 你的一条消息，加上之后直到你下一条消息之前的全部内容。

    每轮是 {'prompt', 'steps', 'finals', 'tail', 'plain'}：finals 是这一轮末尾连续的 Claude 回复（最终答复），
    steps 是它之前的中间过程，tail 是答复之后的零碎提示；plain 表示 steps 里没有真正的过程，不必单独成块。
    复刻点、旧分支这类标记单独成一项 {'mark': 条目}。
    """
    turns, cur = [], None

    def close():
        nonlocal cur
        if cur is None:
            return
        prompt, rest = cur
        cur = None
        tail, finals = [], []
        while rest and rest[-1]['kind'] in MINOR:
            tail.insert(0, rest.pop())
        while rest and rest[-1]['kind'] == 'asst':
            finals.insert(0, rest.pop())
        if not finals:              # 没有最终答复：零碎提示放回原处，保持时间顺序
            rest, tail = rest + tail, []
        plain = not any(it['kind'] in ('asst', 'tools', 'sent') for it in rest)
        if prompt or rest or finals or tail:
            turns.append({'prompt': prompt, 'steps': rest, 'finals': finals, 'tail': tail, 'plain': plain})

    for it in items:
        if it['kind'] in ('fork', 'branch'):
            close()
            turns.append({'mark': it})
        elif it['kind'] == 'user':
            close()
            cur = (it, [])
        else:
            if cur is None:
                cur = (None, [])
            cur[1].append(it)
    close()
    return turns

# ---------- 会话页 ----------


class ServerMode:
    """工具详情和图片留给浏览器按需向本地服务请求。"""
    standalone = False

    def __init__(self, agents=(), labels=None, from_agent=None):
        self.agents = agents
        self.labels = labels or {}
        self.from_agent = from_agent or ''

    def image(self, ref):               # 你发的图片
        return '/img/' + ref

    def shot(self, ref):                # 工具输出里的截图
        return '/img/' + ref

    def local(self, path):              # 应用另存到 tool-results 的截图；别处的路径服务端不给读，这里就不放
        ok = os.path.basename(os.path.dirname(path)) == 'tool-results' and os.path.isfile(path)
        return '/local?p=' + quote(path, safe='') if ok else ''

    def sent(self, ref, path):          # 发给你的图片文件，原位置还在才显示
        return '/sent/' + ref if os.path.isfile(path) else ''

    def agent(self, agent_id):
        if agent_id not in self.agents:
            return ''
        q = ('?from=' + quote(self.from_agent, safe='')) if self.from_agent and self.from_agent != agent_id else ''
        return '/agent/' + quote(agent_id, safe='') + q

    def agent_label(self, agent_id):
        return self.labels.get(agent_id, '')

    def tool_body(self, t):
        return '<div class="tc"></div>'

    def tool_attrs(self, t):
        url = '/api/tool?u=' + t['use'] + ('&r=' + t['res'] if t['res'] else '')
        return ' data-u="%s"' % url


def _ts_us(iso):
    t = local(iso)
    return int(t.timestamp() * 1_000_000) if t else -1


class Renderer:
    def __init__(self, mode, cwd='', src='claude', spend=None):
        self.mode = mode
        self.cwd = cwd
        self._cwd_prefix = (cwd.replace('/', '\\').rstrip('\\').lower() + '\\') if cwd else ''
        self._cwd_cut = len(cwd.rstrip('\\/')) + 1 if cwd else 0
        p = providers.get(src)
        self.who = (p.name, p.initial, ' ' + p.cls if p.cls else '')    # 答复的署名、头像上的字、样式
        paired = sorted((_ts_us(x[0]), k, x) for k, x in enumerate(spend or ()) if _ts_us(x[0]) >= 0)
        self.spend = [x[2] for x in paired]                             # [(时间, 费用, 输出 token)]，按真实时间排好
        self.stamps = [x[0] for x in paired]
        self.ids = set()
        self.toc = []
        self.keys = []                      # 顶层各块的内容指纹，和块一一对应
        self.anchors = []                   # 顶层各块对应的主提问锚点（如 m-xxxx），供左侧目录精准对齐与分块跳转
        self.day = None

    def cost(self, start, end):
        """[start, end) 之间各次回复的费用合计（兼容跨时区 ISO 时间字符串）；没有用量时为 None。"""
        s_us = _ts_us(start) if isinstance(start, str) else (start if start is not None else -1)
        if not self.stamps or s_us < 0:
            return None
        e_us = _ts_us(end) if isinstance(end, str) else end
        i = bisect.bisect_left(self.stamps, s_us)
        j = bisect.bisect_left(self.stamps, e_us) if (e_us is not None and e_us >= 0) else len(self.stamps)
        return sum(x[1] for x in self.spend[i:j]) if j > i else None

    def _turn_costs(self, turns):
        """按轮次单调分配用量花费：兼容跨时区时间字符串与同一秒内快问快答的多轮精确切分。"""
        if not self.stamps:
            return [None] * len(turns)
        starts = [None if t.get('mark') else _ts_us((t['prompt'] or (t['steps'] + t['finals'] + t['tail'])[0]).get('ts'))
                  for t in turns]
        costs, pos, n_sp = [], 0, len(self.stamps)
        for i, t in enumerate(turns):
            s_us = starts[i]
            if t.get('mark') or s_us is None or s_us < 0:
                costs.append(None)
                continue
            nxt = next((x for x in starts[i + 1:] if x is not None and x >= s_us), None)
            i0 = max(pos, bisect.bisect_left(self.stamps, s_us))
            if nxt is None:
                i1 = n_sp
            elif nxt > s_us:
                i1 = max(i0, bisect.bisect_left(self.stamps, nxt))
            else:
                need = max(1, sum(1 for x in t['steps'] + t['finals'] if x['kind'] in ('asst', 'tools')))
                i1 = min(bisect.bisect_right(self.stamps, s_us), i0 + need)
            pos = i1
            costs.append(sum(x[1] for x in self.spend[i0:i1]) if i1 > i0 else None)
        return costs

    def anchor(self, prefix, u):
        key = prefix + u
        if not u or key in self.ids:
            return ''
        self.ids.add(key)
        return ' id="%s"' % key

    def stamp(self, iso):
        t = local(iso)
        if not t:
            return '<time title=""></time>'
        return '<time title="%s">%s</time>' % (t.strftime('%Y-%m-%d %H:%M:%S'), t.strftime('%H:%M'))

    def daymark(self, it, main):
        t = local(it.get('ts'))
        if not main or not t or t.date() == self.day:
            return ''
        self.day = t.date()
        label = '%s 周%s' % (t.strftime('%Y-%m-%d'), WEEK[t.weekday()])
        self.toc.append('<div class="d">%s</div>' % label)
        return '<div class="day"><span>%s</span></div>' % label

    def pics(self, urls, cls='pics'):
        urls = [u for u in urls if u]
        if not urls:
            return ''
        return '<div class="%s">%s</div>' % (cls, ''.join('<img class="pic" loading="lazy" src="%s" alt="图片">' % u for u in urls))

    # ----- 各种条目 -----

    def user(self, it, main):
        anchor = self.anchor('m-', it['u'])
        num = '<a class="num" href="#m-%s" title="这条提问的链接">#%d</a>' % (it['u'], it['n']) if it.get('n') else ''
        tag = '<span class="badge">回复进行中追加</span>' if it.get('queued') else ''
        if main and it.get('n') and anchor:
            self.toc.append('<a href="#m-%s" title="%s"><b>%d</b><span>%s</span></a>' % (
                it['u'], esc(fmt(it['ts']) + '\n' + it['text'][:300]), it['n'], esc(preview(it['text'])[:60] or '（图片）')))
        body = '<div class="body">%s</div>' % md(it['text']) if it['text'] else ''
        return ('<section class="msg user"%s><div class="av">你</div><div class="mc"><header><b>你</b>%s%s%s'
                '<button type="button" class="copy">复制</button></header>%s%s</div></section>'
                % (anchor, self.stamp(it['ts']), num, tag, body, self.pics(self.mode.image(r) for r in it['imgs'])))

    def final(self, it, cost=None):
        spent = '<span class="spent" title="这一轮的用量按 API 价格估算">%s</span>' % money(cost) if cost else ''
        return ('<section class="msg asst%s"%s><div class="av">%s</div><div class="mc"><header><b>%s</b>%s%s'
                '<button type="button" class="copy">复制</button></header><div class="body">%s</div></div></section>'
                % (self.who[2], self.anchor('m-', it['u']), self.who[1], self.who[0], self.stamp(it['ts']), spent, md(it['text'])))

    def step(self, it):
        return '<div class="step"%s>%s<div class="body">%s</div></div>' % (self.anchor('m-', it['u']), self.stamp(it['ts']), md(it['text']))

    def tool(self, t):
        badges = ''
        if t['error']:
            badges += '<span class="badge err">失败</span>'
        if t['nimg']:
            badges += '<span class="badge">%d 图</span>' % t['nimg']
        if not t['res']:
            badges += '<span class="badge">无输出记录</span>'
        ag_ids = t.get('agents') or ([t['agent']] if t.get('agent') else [])
        subs = [(aid, self.mode.agent(aid)) for aid in ag_ids]
        subs = [(aid, u) for aid, u in subs if u]
        get_lbl = getattr(self.mode, 'agent_label', None)
        if len(subs) == 1:
            aid, u = subs[0]
            lbl = get_lbl(aid) if get_lbl else ''
            text = ('查看子代理（%s）→' % esc(lbl[:24])) if lbl else '查看子代理的过程 →'
            badges += '<a class="badge go" href="%s" data-agent="%s" title="%s">%s</a>' % (u, esc(aid), esc(lbl or aid), text)
        elif len(subs) > 1:
            for k, (aid, u) in enumerate(subs, 1):
                lbl = get_lbl(aid) if get_lbl else ''
                text = esc(lbl[:20]) if lbl else ('子代理 %d' % k)
                badges += '<a class="badge go" href="%s" data-agent="%s" title="%s">%s →</a>' % (u, esc(aid), esc(lbl or aid), text)
        raw_hint = t['hint']
        hint = _shorten_path(raw_hint, self._cwd_prefix, self._cwd_cut) if looks_like_path(raw_hint) else raw_hint
        attrs = self.anchor('t-', t['u']) + (' data-r="%s"' % t['ru'] if t['ru'] else '') + self.mode.tool_attrs(t)
        return ('<details class="tool"%s><summary><code>%s</code><span class="hint" title="%s">%s</span>%s</summary>%s</details>'
                % (attrs, esc(t['name']), esc(raw_hint), esc(hint), badges, self.mode.tool_body(t)))

    def tools(self, it):
        cnt = collections.Counter(x['name'] for x in it['tools'])
        label = '、'.join('%s ×%d' % (n, c) if c > 1 else n for n, c in cnt.most_common())
        fails = sum(1 for x in it['tools'] if x['error'])
        shots = [self.mode.shot(r) for x in it['tools'] for r in x['imgs']] + [self.mode.local(p) for x in it['tools'] for p in x['local']]
        inner = ''.join(self.tool(x) for x in it['tools'])
        # 服务模式下将默认折叠的工具明细放入惰性 <template>，把上万条工具调用的初始活 DOM 节点降至零
        if not self.mode.standalone:
            inner = '<template class="lazy-b">%s</template>' % inner
        return ('<details class="tools"><summary><span class="n">%d 次工具调用</span><span class="hint">%s</span>%s</summary>%s</details>%s' % (
            len(it['tools']), esc(label), '<span class="badge err">%d 次失败</span>' % fails if fails else '',
            inner, self.pics(shots, 'thumbs')))

    def sent(self, it):
        shown, names = [], []
        for path, ref in it['files']:
            name = re.split(r'[\\/]', path)[-1]
            url = self.mode.sent(ref, path) if path.lower().endswith(IMAGE_EXT) else ''
            if url:
                shown.append(url)
            else:
                gone = '' if os.path.exists(path) else '<small>已不在原位置</small>'
                names.append('<span class="file" title="%s">%s%s</span>' % (esc(path), esc(name), gone))
        return ('<div class="sent"%s><div class="k">发给你的文件 · %s</div>%s%s%s</div>' % (
            self.anchor('t-', it['u']), fmt(it['ts'], '%H:%M'), '<p>%s</p>' % esc(it['caption']) if it['caption'] else '',
            self.pics(shown), '<div class="files-sent">%s</div>' % ''.join(names) if names else ''))

    def line(self, text, iso, attrs=''):
        return '<div class="line"%s><span>%s · %s</span></div>' % (attrs, text, fmt(iso, '%H:%M'))

    def minor(self, it):
        k = it['kind']
        if k == 'think':
            lead = compact_line(it['text'], 90)
            hint = '<span class="hint">%s</span>' % esc(lead) if lead else ''
            return '<details class="fold think" open><summary>思考过程%s</summary><div class="body">%s</div></details>' % (
                hint, md(it['text']))
        if k == 'summary':
            body = '<div class="body">%s</div>' % md(it['text'])
            if not self.mode.standalone:
                body = '<template class="lazy-b">%s</template>' % body
            return ('<details class="fold"%s><summary>上下文压缩摘要 · %s</summary>%s</details>'
                    % (self.anchor('m-', it['u']), fmt(it['ts'], '%H:%M'), body))
        if k == 'compact':
            how = {'auto': '自动', 'manual': '手动'}.get(it['trigger'], '')
            if it.get('pre') and it.get('post') is not None:
                size = '（%s → %s tokens）' % (tokens(it['pre']), tokens(it['post']))
            elif it.get('pre'):
                size = '（%s tokens）' % tokens(it['pre'])
            else:
                size = ''
            return self.line('上下文已%s压缩%s' % (how, size), it['ts'])
        if k == 'note':
            lead = next((ln.strip()[:80] for ln in (it['text'] or '').splitlines() if ln.strip()), '')
            hint = '<span class="hint">%s</span>' % esc(lead) if lead else ''
            nbadges = ''
            subs = [(aid, self.mode.agent(aid)) for aid in (it.get('agents') or ())]
            subs = [(aid, u) for aid, u in subs if u]
            if subs:
                get_lbl = getattr(self.mode, 'agent_label', None)
                for aid, u in subs[:4]:
                    lbl = (get_lbl(aid) if get_lbl else '') or aid[:8]
                    nbadges += '<a class="badge go" href="%s" data-agent="%s" title="%s">%s →</a>' % (
                        u, esc(aid), esc(lbl), esc(lbl[:20]))
                if len(subs) > 4:
                    nbadges += '<span class="badge">+%d</span>' % (len(subs) - 4)
            pre = '<pre>%s</pre>' % esc(it['text'][:5000])
            if not self.mode.standalone:
                pre = '<template class="lazy-b">%s</template>' % pre
            label = '子代理消息' if it.get('origin') == 'peer' else '系统通知'
            return '<details class="fold sys"><summary>%s · %s%s%s</summary>%s</details>' % (
                label, fmt(it['ts'], '%H:%M'), hint, nbadges, pre)
        if k == 'cmd':
            pre = '<pre>%s</pre>' % esc(it['out'])
            if not self.mode.standalone:
                pre = '<template class="lazy-b">%s</template>' % pre
            return ('<details class="fold sys"><summary>本地命令 <code>%s</code> · %s</summary>%s</details>'
                    % (esc((it['cmd'] + ' ' + it['args']).strip()[:120]), fmt(it['ts'], '%H:%M'), pre))
        if k == 'stop':
            return self.line('你中断了这次回复', it['ts'])
        if k == 'auto':
            return self.line('额度恢复，应用自动发送了“继续”', it['ts'])
        if k == 'notice':
            return self.line(esc(it['text'][:300]), it['ts'], self.anchor('m-', it['u']))
        return ''

    def _peer_note_parts(self, raw_text):
        s = (raw_text or '').strip()
        route_hdr, body_txt = '', s
        if s.startswith('['):
            m = re.match(r'^\[([^\]]+)\][ \t]*\r?\n?(.*)$', s, re.S)
            if m:
                route_hdr = m.group(1).strip()
                body_txt = m.group(2).strip()
        is_enc = (not body_txt
                  or body_txt.startswith('（Codex 已加密')
                  or body_txt.startswith('（该条代理消息'))
        return route_hdr, body_txt, is_enc

    def note_group(self, notes):
        """连续 2 条及以上子代理对等通信通知：聚合成单个折叠块，消除单轮数十条通信刷屏墙。"""
        t0 = fmt(notes[0].get('ts'), '%H:%M')
        t1 = fmt(notes[-1].get('ts'), '%H:%M')
        tspan = ('%s–%s' % (t0, t1)) if (t0 and t1 and t0 != t1) else (t0 or t1)
        get_lbl = getattr(self.mode, 'agent_label', None)
        ag_counts = collections.Counter()
        first_seen = {}
        plain_n = 0
        first_plain_pv = ''
        parsed_rows = []
        for idx, nt in enumerate(notes):
            aids = list(dict.fromkeys(nt.get('agents') or ()))
            for aid in aids:
                ag_counts[aid] += 1
                first_seen.setdefault(aid, idx)
            route_hdr, body_txt, is_enc = self._peer_note_parts(nt.get('text') or '')
            if not is_enc and body_txt:
                plain_n += 1
                if not first_plain_pv:
                    first_plain_pv = next((ln.strip()[:56] for ln in body_txt.splitlines() if ln.strip()), '')
            parsed_rows.append((nt, aids, route_hdr, body_txt, is_enc))

        ranked_aids = sorted(ag_counts, key=lambda a: (-ag_counts[a], first_seen[a]))
        freq_parts = []
        for aid in ranked_aids[:4]:
            lbl = (get_lbl(aid) if get_lbl else '') or aid[:8]
            cnt = ag_counts[aid]
            freq_parts.append(('%s ×%d' % (lbl, cnt)) if cnt > 1 else lbl)
        if len(ranked_aids) > 4:
            freq_parts.append('+%d' % (len(ranked_aids) - 4))

        hint_bits = []
        if freq_parts:
            hint_bits.append('、'.join(freq_parts))
        if plain_n > 0 and first_plain_pv:
            hint_bits.append(('含 %d 条明文：%s' % (plain_n, first_plain_pv)) if plain_n < len(notes) else first_plain_pv)
        elif plain_n == 0:
            hint_bits.append('加密路由')
        hint_html = '<span class="hint">%s</span>' % esc(' · '.join(hint_bits)) if hint_bits else ''

        nbadges = ''
        linked = [(aid, self.mode.agent(aid)) for aid in ranked_aids]
        linked = [(aid, u) for aid, u in linked if u]
        for aid, u in linked[:3]:
            lbl = (get_lbl(aid) if get_lbl else '') or aid[:8]
            nbadges += '<a class="badge go" href="%s" data-agent="%s" title="%s">%s →</a>' % (
                u, esc(aid), esc(lbl), esc(lbl[:20]))
        if len(linked) > 3:
            nbadges += '<span class="badge">+%d</span>' % (len(linked) - 3)

        items_html = []
        for nt, aids, route_hdr, body_txt, is_enc in parsed_rows:
            t_str = fmt(nt.get('ts'), '%H:%M:%S') or fmt(nt.get('ts'), '%H:%M')
            h_parts = []
            if t_str:
                h_parts.append('<time>%s</time>' % esc(t_str))
            if route_hdr:
                h_parts.append('<span class="ng-route">%s</span>' % esc(route_hdr))
            for aid in aids[:2]:
                u = self.mode.agent(aid)
                if u:
                    lbl = (get_lbl(aid) if get_lbl else '') or aid[:8]
                    h_parts.append('<a class="badge go" href="%s" data-agent="%s" title="%s">%s →</a>' % (
                        u, esc(aid), esc(lbl), esc(lbl[:20])))
            hdr = '<div class="ng-h">%s</div>' % ''.join(h_parts) if h_parts else ''
            if is_enc:
                b_html = '<div class="ng-body muted">%s</div>' % esc(body_txt or '（加密路由）')
            else:
                b_html = '<pre class="ng-body">%s</pre>' % esc(body_txt[:5000])
            items_html.append('<div class="ng-item%s">%s%s</div>' % (' enc' if is_enc else '', hdr, b_html))

        inner = '<div class="ng-list">%s</div>' % ''.join(items_html)
        if not self.mode.standalone:
            inner = '<template class="lazy-b">%s</template>' % inner
        time_html = '<time>%s</time>' % esc(tspan) if tspan else ''
        return '<details class="fold sys note-group"><summary><b>%d 条子代理消息</b>%s%s%s</summary>%s</details>' % (
            len(notes), hint_html, nbadges, time_html, inner)

    def flow(self, items, main):
        """一轮里的中间内容，按时间顺序；连续 ≥2 条对等子代理通知自动聚合折叠。"""
        out = []
        n = len(items)
        i = 0
        while i < n:
            it = items[i]
            k = it['kind']
            if k == 'note' and it.get('origin') == 'peer':
                j = i + 1
                while j < n and items[j]['kind'] == 'note' and items[j].get('origin') == 'peer':
                    j += 1
                if j - i >= 2:
                    out.append(self.note_group(items[i:j]))
                else:
                    out.append(self.minor(it))
                i = j
                continue
            if k in ('asst', 'tools', 'sent'):
                out.append(self.daymark(it, main))
            out.append(self.step(it) if k == 'asst' else self.tools(it) if k == 'tools' else self.sent(it) if k == 'sent' else self.minor(it))
            i += 1
        return out

    def steps(self, t, main, cost=None):
        """中间过程：可以整块折起来，只留最终答复。cost 是这一轮的费用估算。"""
        says = sum(1 for it in t['steps'] if it['kind'] == 'asst')
        calls = sum(len(it['tools']) for it in t['steps'] if it['kind'] == 'tools')
        peers = sum(1 for it in t['steps'] if it['kind'] == 'note' and it.get('origin') == 'peer')
        shots = sum(x['nimg'] for it in t['steps'] if it['kind'] == 'tools' for x in it['tools'])
        parts = [p for p in ('%d 段说明' % says if says else '', '%d 次工具调用' % calls if calls else '',
                             '%d 条代理通信' % peers if peers else '', '%d 张截图' % shots if shots else '') if p]
        start = (t['prompt'] or t['steps'][0]).get('ts')
        end = (t['finals'][0] if t['finals'] else t['steps'][-1]).get('ts')
        took = duration(start, end)
        if took:
            parts.append('用时 ' + took)
        if cost:
            parts.append(money(cost))
        if not t['finals']:
            parts.append('这一轮没有最终答复')
        # 过程长的时候，读到底部也给一个折起的入口，不用滚回去找开头那一行
        fold = '<button type="button" class="fold-up" data-act="fold">收起这段过程</button>' if len(t['steps']) >= 5 else ''
        return ('<details class="steps" open><summary title="点击折起或展开这一轮的中间过程"><b>过程</b><span>%s</span></summary>'
                '<div class="rail">%s%s</div></details>' % (' · '.join(parts), ''.join(self.flow(t['steps'], main)), fold))

    def conversation(self, items, main=True, cache=None):
        """→ 顶层块的列表：日期分隔、一轮对话、复刻点、旧分支。主对话里的块带内容指纹（记在 self.keys）。
        实时更新时复用未变化前缀轮次的渲染结果，避免对上百轮超大会话从头跑 Markdown 渲染。"""
        out = []
        turns = split_turns(items)
        # 每一轮从你的提问开始，到下一轮的提问为止；这段时间里的回复用量算这一轮的
        costs = self._turn_costs(turns) if main else [None] * len(turns)
        get_lbl = getattr(self.mode, 'agent_label', None)
        ref_set = set()
        for it in items:
            if it['kind'] == 'tools':
                for x in it['tools']:
                    for aid in (x.get('agents') or ([x['agent']] if x.get('agent') else ())):
                        ref_set.add(aid)
            elif it['kind'] == 'note' and it.get('agents'):
                ref_set.update(it['agents'])
        agents_sig = tuple((aid, self.mode.agent(aid), get_lbl(aid) if get_lbl else '') for aid in sorted(ref_set))
        can_reuse = bool(main and cache and cache.get('agents_sig') == agents_sig and 'anchors' in cache)
        c_turns, c_costs, c_sdays, c_edays, c_blocks, c_keys, c_anchors, c_tocs, c_ids = [], [], [], [], [], [], [], [], []
        prev_turns = cache['turns'] if can_reuse else ()
        reuse_ok = can_reuse
        for i, t in enumerate(turns):
            cost = costs[i]
            sday = self.day
            if reuse_ok and i < len(prev_turns) and cache['sdays'][i] == sday and cache['costs'][i] == cost and prev_turns[i] == t:
                bks = cache['blocks'][i]
                ks = cache['keys'][i]
                ancs = cache['anchors'][i]
                tcs = cache['tocs'][i]
                ids_i = cache['ids'][i]
                eday = cache['edays'][i]
                out.extend(bks)
                self.keys.extend(ks)
                self.anchors.extend(ancs)
                self.toc.extend(tcs)
                self.ids.update(ids_i)
                self.day = eday
            else:
                reuse_ok = False
                toc0, ids0 = len(self.toc), len(self.ids)
                old_ids = set(self.ids) if main else None
                bks, ks, ancs = [], [], []

                def emit(block, anc=''):
                    if block:
                        if main:
                            extra_attr = (' data-a="%s"' % anc) if anc else ''
                            block, k = keyed(block, extra_attr)
                            self.keys.append(k)
                            self.anchors.append(anc)
                            ks.append(k)
                            ancs.append(anc)
                        out.append(block)
                        bks.append(block)

                mark = t.get('mark')
                if mark and mark['kind'] == 'fork':
                    emit('<div class="forkline"><span>以上来自原会话 · 从这里开始是复刻后的内容</span></div>')
                    self.toc.append('<div class="d fk">复刻点</div>')
                elif mark:
                    n = sum(1 for x in mark['items'] if x['kind'] in ('user', 'asst'))
                    emit('<details class="fold branch"><summary>改写前的旧分支（%d 条消息，应用里已不显示）· %s</summary>%s</details>'
                         % (n, fmt(mark['ts'], '%H:%M'), ''.join(self.conversation(mark['items'], main=False))))
                else:
                    emit(self.daymark(t['prompt'] or (t['steps'] + t['finals'] + t['tail'])[0], main))
                    p = t['prompt']
                    turn_anc = ('m-' + p['u']) if (main and p and p.get('n') and p.get('u') and ('m-' + p['u']) not in self.ids) else ''
                    parts = [self.user(p, main)] if p else []
                    parts += self.flow(t['steps'], main) if t['plain'] else [self.steps(t, main, cost)]
                    for k, f in enumerate(t['finals']):
                        last = t['plain'] and k == len(t['finals']) - 1     # 没有过程可折的一轮，费用写在答复上
                        parts += [self.daymark(f, main), self.final(f, cost if last else None)]
                    parts += self.flow(t['tail'], main)
                    emit('<article class="turn">%s</article>' % ''.join(parts), turn_anc)
                tcs = self.toc[toc0:]
                ids_i = (self.ids - old_ids) if main and len(self.ids) > ids0 else ()
                eday = self.day
            if main:
                c_turns.append(t)
                c_costs.append(cost)
                c_sdays.append(sday)
                c_edays.append(eday)
                c_blocks.append(bks)
                c_keys.append(ks)
                c_anchors.append(ancs)
                c_tocs.append(tcs)
                c_ids.append(ids_i)
        if main:
            self.turn_cache = {
                'agents_sig': agents_sig, 'turns': c_turns, 'costs': c_costs,
                'sdays': c_sdays, 'edays': c_edays, 'blocks': c_blocks, 'keys': c_keys, 'anchors': c_anchors,
                'tocs': c_tocs, 'ids': c_ids,
            }
        return out


def changed_files(c, cwd):
    if not c.get('changed'):
        return ''
    rows = []
    for path, n, u in c['changed']:
        name = re.split(r'[\\/]', path)[-1]
        folder = path[:len(path) - len(name)].rstrip('\\/')
        same = folder.replace('\\', '/').lower() == cwd.replace('\\', '/').rstrip('/').lower()
        rows.append('<li><a href="#t-%s" title="%s"><b>%s</b>%s</a>%s</li>' % (
            u, esc(path), esc(name), '' if same or not folder else '<small>%s</small>' % esc(short_path(folder, cwd, 70)),
            '<small>×%d</small>' % n if n > 1 else ''))
    return '<details class="files"><summary>修改过 %d 个文件</summary><ul>%s</ul></details>' % (len(c['changed']), ''.join(rows))


def _sub_meta(a, include_state=True):
    meta = []
    if a.get('role') and a['role'] != a['name']:
        meta.append(a['role'])
    if a.get('model'):
        meta.append(a['model'])
    if include_state:
        st = a.get('state')
        if st == 'running':
            meta.append('运行中')
        elif st in ('killed', 'finished'):
            meta.append('已结束')
    return meta


def subagents_pill(info, mode):
    """会话工作区顶栏的子代理 / Swarm 状态胶囊（按 G 或点击可直达右侧工作区 / 协作图）。"""
    subs = (info or {}).get('subagents') or []
    cs = (info or {}).get('collab_summary')
    if (not subs and not cs) or mode.standalone:
        return ''
    is_swarm = bool(cs and cs.get('is_swarm'))
    is_net = is_swarm or bool(cs and (cs.get('edges') or 0) > 0) or len(subs) >= 2
    running = sum(1 for a in subs if a.get('state') == 'running')
    cls = 'sub-pill run' if running else 'sub-pill'
    ic = icon('swarm') if is_net else icon('agents')
    lbl = ('Swarm · %d' % len(subs)) if is_swarm else ('%d 个子代理' % len(subs))
    run_html = '<span class="sp-run">%d 运行中</span>' % running if running else ''
    return ('<button type="button" class="%s" data-act="subagents" title="查看子代理与协作（G）">'
            '%s<span>%s</span>%s</button>' % (cls, ic, lbl, run_html))


def inspector_aside(info):
    """会话页右侧可折叠三标签工作区检查器（工作区 / 协作图 / 详情）。"""
    if not info:
        return ''
    has_collab = '' if info.get('collab_summary') else ' hidden'
    subs = info.get('subagents') or []
    has_run = '' if any(a.get('state') == 'running' for a in subs) else ' hidden'
    return (
        '<aside class="insp" id="insp" aria-label="会话工作区">'
        '<div class="insp-head">'
        '<div class="insp-tabs" role="tablist">'
        '<button type="button" role="tab" data-it="ws" class="on">工作区<i class="tab-dot"%s></i></button>'
        '<button type="button" role="tab" data-it="collab"%s>协作图</button>'
        '<button type="button" role="tab" data-it="info">详情</button>'
        '</div>'
        '<button type="button" class="ib sm" data-act="panel" title="收起右侧面板（]）" aria-label="收起右侧面板">%s</button>'
        '</div>'
        '<div class="insp-body" id="insp-body"></div>'
        '</aside>' % (has_run, has_collab, icon('x'))
    )


def subagents_strip(info, mode):
    """会话概览头部的紧凑横向子代理胶囊带（常驻可见，离线导出亦保留参与者概览）。"""
    subs = (info or {}).get('subagents') or []
    if not subs:
        return ''
    chips = []
    for idx, a in enumerate(subs):
        aid = a['id']
        st = a.get('state') or ''
        dot_cls = ('sdot ' + st) if st in ('running', 'finished', 'killed') else 'sdot'
        cls_bits = ['sub-chip']
        if st == 'running':
            cls_bits.append('run')
        if idx >= 8:
            cls_bits.append('extra')
        cls = ' '.join(cls_bits)
        short_meta = a.get('model') or (a.get('role') if a.get('role') and a['role'] != a['name'] else '') or ''
        meta_html = '<small>%s</small>' % esc(short_meta) if short_meta else ''
        tip = esc(' · '.join([a['name']] + _sub_meta(a, include_state=True)))
        if mode.standalone:
            chips.append('<span class="%s" title="%s"><i class="%s"></i><b>%s</b>%s</span>'
                         % (cls, tip, dot_cls, esc(a['name']), meta_html))
        else:
            url = mode.agent(aid) or ('/agent/' + quote(aid, safe=''))
            chips.append('<a class="%s" href="%s" data-agent="%s" title="%s"><i class="%s"></i><b>%s</b>%s</a>'
                         % (cls, url, esc(aid), tip, dot_cls, esc(a['name']), meta_html))
    if len(subs) > 8:
        chips.append('<button type="button" class="sub-more" data-act="submore" aria-expanded="false">+%d 更多</button>'
                     % (len(subs) - 8))
    return '<div class="sub-strip">%s</div>' % ''.join(chips)


def agent_fragment(s, c, mode, info):
    """给会话页内嵌子代理抽屉（/api/agent）用的片段与元信息，复用同一套 Renderer。"""
    src = getattr(s, 'src', 'claude') or 'claude'
    r = Renderer(mode, s.cwd, src, c.get('spend'))
    blocks = r.conversation(c['items'], main=False)
    u = c.get('usage') or {}
    return {
        'id': info['cli'], 'src': src, 'title': c['title'],
        'model': s.model, 'model_name': model_name(s.model) if s.model else '', 'effort': s.effort,
        'state': info.get('agent_state') or '', 'role': info.get('agent_role') or '',
        'path': info.get('agent_path') or '',
        'first': c['first'], 'last': c['last'],
        'counts': info['counts'], 'usage': u,
        'cost_text': cost_text(u) if u.get('n') else '', 'usage_tip': usage_tip(u) if u.get('n') else '',
        'subagents': info.get('subagents') or [],
        'peers': info.get('peers') or [],
        'changed_html': changed_files(c, s.cwd),
        'html': '\n'.join(blocks),
        'url': '/agent/' + quote(info['cli'], safe=''),
    }


VIEW = ('<div class="seg" id="view" title="完整：全部内容（默认展开思考）；对话：隐藏工具调用和思考过程；'
        '结果：隐藏中间过程，只看提问与最终答复（按 1 / 2 / 3 切换）">'
        '<button type="button" data-v="full">完整</button>'
        '<button type="button" data-v="chat">对话</button><button type="button" data-v="result">结果</button></div>')
LIVE = ('<button type="button" class="live" data-act="live" title="实时更新：有新记录时自动显示，不用刷新页面（点击暂停或继续）">'
        '<i></i><span>实时</span></button>')


def embed(name, data):
    """把数据放进页面，供页面脚本读取（导出的独立文件也靠它，不需要服务）。"""
    return '<script type="application/json" id="%s">%s</script>' % (name, json.dumps(data, ensure_ascii=False).replace('</', '<\\/'))


def cost_text(u):
    """会话或分组的费用：暂缺价格的模型不计入，有这种情况时金额后面加个 +。"""
    if u['cost']:
        return money(u['cost']) + ('+' if u['unpriced'] else '')
    return '暂缺价格' if u['unpriced'] else money(0)


def usage_tip(u):
    rate = '，缓存命中 %.1f%%' % (u['rate'] * 100) if u.get('rate') is not None else ''
    extra = ''
    if u.get('unpriced'):
        ms = u.get('unpriced_models') or []
        if ms:
            extra = ' 其中 %d 次回复暂缺价格（%s），可在 prices.json 补充。' % (u['unpriced'], '、'.join(ms))
        else:
            extra = ' 其中 %d 次回复未记录模型，未计入。' % u['unpriced']
    return '按 API 价格估算：%d 次回复，%s tokens%s。订阅不按 token 计费，这是同样的用量按 API 计价的金额。%s' % (
        u['n'], num(u['tokens']), rate, extra)


def session_view(s, c, mode, parent=None, state='', back=None, info=None, cache=None, collab=None):
    """会话页的各部分，整页由 session_html 拼起来。服务把变了的块单独发给已经打开的页面，所以分开存放。

    parent: (页面编号, 标题)，仅复刻的会话有。state: 内容指纹，页面据此实时更新。
    back: (地址, 文字)，子代理页用它回到调用它的会话。info: 详情面板的数据。"""
    src = getattr(s, 'src', 'claude') or 'claude'
    r = Renderer(mode, s.cwd, src, c.get('spend'))
    blocks = r.conversation(c['items'], cache=cache)
    live = not mode.standalone and not back         # 有本地服务可问、并且是一个真正的会话
    info = info or {}
    ident = info.get('id') or info.get('cli')
    facts = []
    if ident:
        facts.append('<button type="button" class="idchip" data-copy="%s" data-copied="会话 ID" title="点击复制完整的会话 ID：%s">'
                     '<span>ID</span><code>%s</code>%s</button>' % (esc(ident), esc(ident), esc(s.page or ident[:8]), icon('copy')))
    facts.append('<span>%s → %s</span>' % (fmt(c['first'], '%m-%d %H:%M'), fmt(c['last'], '%m-%d %H:%M')))
    facts.append('<span>%d 问</span><span>%d 答</span><span>%d 次工具调用</span>' % (c['n_user'], c['n_asst'], c['n_tools']))
    if c['nfiles'] > 1:
        facts.append('<span>由 %d 份记录合并</span>' % c['nfiles'])
    if c.get('n_branch'):
        facts.append('<span>%d 处改写</span>' % c['n_branch'])
    if getattr(s, 'model', ''):
        facts.append('<span>%s%s</span>' % (esc(model_name(s.model)), ' · ' + esc(s.effort) if s.effort else ''))
    u = c.get('usage')
    if u and u['n']:
        facts.append('<span class="spent" title="%s">%s</span>' % (esc(usage_tip(u)), cost_text(u)))
    if info:
        facts.append('<button type="button" class="linkish" data-act="info">详情</button>')
    crumbs = '<span class="proj" title="%s"><i style="background:hsl(%d 55%% 55%%)"></i>%s</span>' % (esc(s.cwd), hue(s.proj), esc(s.proj))
    crumbs += acct_chip(info.get('account'))
    crumbs += src_badge(src)
    if info.get('is_agent'):
        crumbs += '<span class="badge">子代理</span>'
        if info.get('agent_state') == 'running':
            crumbs += '<span class="badge">运行中</span>'
        elif info.get('agent_state') in ('killed', 'finished'):
            crumbs += '<span class="badge">已结束</span>'
    if parent:
        crumbs += '<span class="badge">复刻自 %s</span>' % (
            esc(parent[1]) if mode.standalone else '<a href="/s/%s">%s</a>' % (parent[0], esc(parent[1])))
    if getattr(s, 'archived', False):
        crumbs += '<span class="badge">已归档</span>'

    more = ('<button type="button" data-act="tools">展开全部工具调用</button>'
            '<button type="button" data-act="thinks">折叠全部思考</button>')
    tools = ''
    if info:
        tools += ibutton('panel', '右侧面板（] 开关 · I 详情）', ' data-act="panel" aria-expanded="false"')
    if live:
        tools = LIVE + ibutton('refresh', '立刻重读磁盘（R）', ' data-act="refresh"') + tools
        if info.get('link'):
            tools += ('<a class="ib" href="%s" title="在 Claude 应用中打开这个会话（有多个 Claude 时由系统默认的那个打开）" '
                      'aria-label="在 Claude 应用中打开">%s</a>' % (esc(info['link']), icon('open')))
        more += ('<a href="/export/%s.html">导出 HTML<small>单个文件，可离线打开</small></a>'
                 '<a href="/export/%s.html?images=1">导出 HTML（含截图）<small>文件可能很大</small></a>'
                 '<a href="/export/%s.md">导出 Markdown<small>只有对话文字</small></a>' % (s.page, s.page, s.page))
    elif back and not mode.standalone:
        tools = ibutton('refresh', '立刻重读磁盘', ' data-act="reload"') + tools
    more += '<button type="button" data-act="keys">键盘快捷键<small>按 ? 也可以打开</small></button>'
    search = ('<label class="find-in">%s<input id="fq" type="search" placeholder="搜索本会话…" '
              'title="空格分隔多个词；按 / 聚焦，Enter 下一处，Shift+Enter 上一处"></label>' % icon('search'))
    sub_pill_html = subagents_pill(info, mode)
    bar_nav = ''
    if back:
        bar_nav += '<a class="ib bar-nav" href="%s" title="%s" aria-label="%s">%s</a>' % (
            back[0], esc(back[1]), esc(back[1]), icon('back'))
    elif not mode.standalone:
        bar_nav += '<a class="ib bar-nav" href="/" title="全部会话" aria-label="全部会话">%s</a>' % icon('back')
    if r.toc:
        bar_nav += ('<button type="button" class="ib bar-nav" data-act="toc" title="提问目录" aria-label="提问目录" '
                    'aria-expanded="false">%s</button>' % icon('list'))
    bar = ('<div class="bar">' + bar_nav + VIEW + sub_pill_html + '<span class="sp"></span>' + search + tools
           + '<details class="menu"><summary class="ib" title="更多" aria-label="更多">' + icon('more') + '</summary><div>' + more
           + '</div></details>' + THEME_BUTTON + '</div>')
    if back:
        home = '<a class="back" href="%s">%s%s</a>' % (back[0], icon('left'), esc(back[1]))
    else:
        home = '' if mode.standalone else '<a class="back" href="/">%s全部会话</a>' % icon('left')
    nav_ctx = ('<div class="nav-ctx"><span class="proj" title="%s"><i style="background:hsl(%d 55%% 55%%)"></i>%s</span>%s</div>'
               % (esc(s.cwd), hue(s.proj), esc(s.proj), src_badge(src)))
    toc = ''.join(r.toc)
    nav = ('<div class="nav-top">' + home + nav_ctx + '</div>'
           '<div class="navhead"><span>提问目录</span>'
           '<button type="button" class="toc-sort" data-act="tocsort" title="切换提问目录顺序">'
           '%s<span>正序</span></button></div><div class="toc">' % icon('sort') + toc + '</div>')
    chunked = bool(live and (len(blocks) > CHUNK_BLOCKS or sum(len(b) for b in blocks) > CHUNK_BYTES))
    attrs = ' data-page="%s" data-state="/api/state?page=%s" data-sig="%s"' % (s.page, s.page, state) if live else ''
    if not mode.standalone:
        attrs += ' data-served="1"'
    if chunked:
        attrs += ' data-chunked="1"'
    attrs += ' data-src="%s"' % providers.get(src).key
    head_html = ''.join(['<header class="head"><div class="crumbs">', crumbs, '</div><h1>', esc(c['title']), '</h1><div class="facts">',
                         ''.join(facts), '</div>', subagents_strip(info, mode), changed_files(c, s.cwd), '</header>'])
    # 拼接而不是 % 格式化：内嵌的样式和脚本里有 % 号
    top = ''.join([head(c['title'], mode.standalone), '<body class="session"', attrs, '>', SPRITE,
                   '<div class="progress"></div><div class="layout"><nav>', nav, '</nav><main>', bar, '<div class="page">'])
    return {'title': c['title'], 'sig': state, 'top': top, 'head': head_html, 'toc': toc,
            'blocks': blocks, 'keys': r.keys, 'anchors': r.anchors, 'chunked': chunked, 'info': info or None,
            'collab': collab or None, 'standalone': mode.standalone, 'turn_cache': getattr(r, 'turn_cache', None)}


def session_html(v):
    if v.get('chunked'):
        parts, used = [], 0
        bks, ks, ancs = v['blocks'], v['keys'], v.get('anchors') or ()
        for i, b in enumerate(bks):
            if i < INIT_MIN or (i < INIT_MAX and used + len(b) <= INIT_BUDGET):
                parts.append(b)
                used += len(b)
            else:
                anc = ancs[i] if i < len(ancs) else ''
                parts.append(slot_html(i, ks[i], anc, _est_block_height(b)))
        flow_html = '\n'.join(parts)
    else:
        flow_html = '\n'.join(v['blocks'])
    insp_html = inspector_aside(v.get('info'))
    return ''.join([v['top'], v['head'], '<div id="flow">', flow_html, '</div></div></main>', insp_html, '</div>',
                    embed('info', v['info']) if v['info'] else '',
                    embed('collab', v['collab']) if v.get('collab') else '',
                    scripts('session', v['standalone']), '</body></html>'])


def session_page(s, c, mode, parent=None, state='', back=None, info=None, collab=None):
    return session_html(session_view(s, c, mode, parent, state, back, info, collab=collab))

# ---------- 索引页、统计页 ----------


def sidebar(counts, page):
    """左边栏顶部：标识与右上角 会话/统计 滑块；来源切换（多来源并列 + 独立的小“全部”按钮）。"""
    active = [(p.key, p.name, counts.get(p.key, 0)) for p in providers.PROVIDERS.values() if counts.get(p.key, 0)]
    srcs = ''
    if len(active) >= 2:
        names = '、'.join(lbl for _, lbl, _ in active)
        btns = ''.join('<button type="button" data-s="%s">%s<small>%d</small></button>' % x for x in active)
        cls = 'seg srcs s3' if len(active) >= 3 else 'seg srcs'
        srcs = ('<div class="src-row" id="src">'
                '<div class="%s" title="在 %s 之间切换（按 S 循环切换）">%s</div>'
                '<button type="button" class="src-all" data-s="all" title="同时显示 %s">全部</button></div>'
                % (cls, names, btns, names))
    on = lambda p: ' class="on" aria-current="page"' if p == page else ''
    return ('<div class="side-top"><a class="brand" href="/"><img src="/static/icon.svg" width="26" height="26" alt="">'
            '<span>Sessiontool</span></a>'
            '<nav class="modes" data-page="%s" aria-label="页面">'
            '<a href="/"%s>会话</a><a href="/stats"%s>统计</a></nav></div>' % (page, on('list'), on('stats')) + srcs)


def index_row(s, c, depth, now, i, accounts):
    tags = src_badge(s.src, 'srcb')
    if s.parent:
        tags += '<span class="badge">复刻</span>'
    if s.archived:
        tags += '<span class="badge">已归档</span>'
    if s.orphan:
        tags += '<span class="badge">不在应用列表中</span>'
    first, recent = preview(c['first_prompt']), preview(c['last_prompt'])
    if c['n_user'] > 1 and recent and recent != first:      # 聊了不止一轮：显示最近在做什么，比重复开头有用
        sub = '<span class="lbl">最近</span>' + esc(recent)
    else:
        sub = esc(first) or '（没有文字提问）'
    ident = s.cli_ids[-1] if getattr(s, 'unlisted', False) or s.orphan or s.src != 'claude' else s.id
    acts = ('<button type="button" class="ib sm" data-copy="%s" data-copied="会话 ID" title="复制会话 ID" aria-label="复制会话 ID">%s</button>'
            '<button type="button" class="ib sm" data-act="info" title="详情" aria-label="详情">%s</button>'
            % (esc(ident), icon('copy'), icon('info')))
    u = c.get('usage') or {}
    spent = '<span class="spent" title="%s">%s</span>' % (esc(usage_tip(u)), cost_text(u)) if u.get('n') else ''
    n_ag = len(getattr(s, 'agent_ids', None) or s.agent_files)
    n_run = getattr(s, 'running_agents', 0)
    is_sw = getattr(s, 'is_swarm', False)
    if is_sw:
        ag_cls = 'badge ag swarm run' if n_run else 'badge ag swarm'
        sw_t = getattr(s, 'swarm_title', '') or ''
        tip_bits = ['Swarm 协作' + (('：' + sw_t) if sw_t else '')]
        if n_ag:
            tip_bits.append(('%d 个成员（%d 个运行中）' % (n_ag, n_run)) if n_run else ('%d 个成员' % n_ag))
        subcnt = '<span class="%s" title="%s">%sSwarm%s</span>' % (
            ag_cls, esc(' · '.join(tip_bits)), icon('swarm'), (' · %d' % n_ag) if n_ag else '')
    elif n_ag:
        ag_cls = 'badge ag run' if n_run else 'badge ag'
        ag_tip = ('包含 %d 个子代理（%d 个运行中）' % (n_ag, n_run)) if n_run else ('包含 %d 个子代理' % n_ag)
        subcnt = '<span class="%s" title="%s">%s%d 个子代理</span>' % (ag_cls, ag_tip, icon('agents'), n_ag)
    else:
        subcnt = ''
    return ('<div class="row%s%s" data-page="%s" data-p="%s" data-t="%s" data-a="%s" data-src="%s" data-acct="%s" '
            'style="--d:%d;--i:%d;--c:hsl(%d 55%% 55%%)">'
            '<a class="cover" href="/s/%s" aria-label="%s"></a>'
            '<div class="r1"><span class="title">%s</span>%s%s<time title="%s">%s</time></div>'
            '<div class="r2">%s</div>'
            '<div class="r3"><span class="proj"><i></i>%s</span><span>%d 问</span><span>%d 答</span>%s%s<span>%s</span>'
            '<span class="acts">%s</span></div></div>'
            % (' child' if depth else '', ' stagger' if i < 16 else '', s.page, esc(s.proj), esc(c['title'].lower()),
               '1' if s.archived else '', s.src, esc(s.account), min(depth, 3), min(i, 16), hue(s.proj), s.page, esc(c['title']),
               esc(c['title']), acct_chip(accounts.get(s.account)), tags, fmt(c['last']), when(c['last'], now), sub,
               esc(s.proj), c['n_user'], c['n_asst'], subcnt, spent, size(s.size), acts))


def index_page(entries, state='', accounts=None):
    """entries: [(session, content, 层级, 所在家族的最后活动时间)]，复刻的会话紧跟在原会话后面。"""
    accounts = accounts or {}
    now = datetime.now().astimezone()
    out, last_bucket = [], None
    for i, (s, c, depth, family_last) in enumerate(entries):
        b = bucket(family_last, now)
        if b != last_bucket:
            if last_bucket is not None:
                out.append('</section>')
            out.append('<section class="bucket"><h2>%s</h2>' % b)
            last_bucket = b
        out.append(index_row(s, c, depth, now, i, accounts))
    if last_bucket is not None:
        out.append('</section>')
    # 项目按最近活动排序，和列表一致；各来源分别计数，切换来源时页面脚本据此显示
    projects, people = collections.OrderedDict(), collections.OrderedDict()
    for s, _, _, _ in entries:
        projects.setdefault(s.proj, collections.Counter())[s.src] += 1
        if s.account:
            people.setdefault(s.account, collections.Counter())[s.src] += 1
    counts = collections.Counter(s.src for s, _, _, _ in entries)
    tabs = ('<button type="button" class="tab on" data-p=""%s><span>全部会话</span><small></small></button>'
            % count_attrs(counts)) + ''.join(
        '<button type="button" class="tab" data-p="%s"%s><i style="background:hsl(%d 55%% 55%%)"></i>'
        '<span>%s</span><small></small></button>' % (esc(p), count_attrs(n), hue(p), esc(p)) for p, n in projects.items())
    acct_box = ''
    if people:
        acct_opts = ('<button type="button" class="tab on" data-acct=""%s>'
                     '<span>全部账号</span><small></small></button>' % count_attrs(counts)) + ''.join(
            '<button type="button" class="tab" data-acct="%s"%s title="%s">'
            '<i style="background:hsl(%d 55%% 55%%)"></i><span>%s</span><small></small></button>'
            % (esc(k), count_attrs(n), esc((accounts.get(k) or {}).get('email') or k),
               hue((accounts.get(k) or {}).get('email') or k), esc((accounts.get(k) or {}).get('name') or k[:8]))
            for k, n in people.items())
        acct_box = ('<div class="side-acct"><div class="side-h">账号</div><details class="menu acct-dd" id="ac">'
                    '<summary title="按账号筛选会话">'
                    '<span class="ac-cur"><i id="ac-dot" hidden></i><span id="ac-name">全部账号</span></span>'
                    '<small id="ac-cnt"></small>%s</summary>'
                    '<div>%s</div></details></div>' % (icon('chev'), acct_opts))
    total = sum(s.size for s, _, _, _ in entries)
    empty = '' if entries else '<p class="empty">还没有找到任何会话记录。</p>'
    return ''.join([
        head('会话记录 · Sessiontool', False), '<body class="index" data-state="/api/state" data-sig="', state, '">', SPRITE,
        '<div class="shell"><aside><div class="side-head">', sidebar(counts, 'list'), acct_box, '</div>',
        '<div class="side-scroll" id="side-scroll"><div class="side-h">项目</div><div class="tabs" id="pj">', tabs, '</div></div>',
        '<div class="side-bottom"><div class="side-opts"><div class="side-h">选项</div>'
        '<label class="tg"><input type="checkbox" id="ar" checked> 显示已归档的会话</label>'
        '<label class="tg"><input type="checkbox" id="tl"> 搜索时包含工具调用与输出</label></div>',
        '<div class="side-foot"><span id="totals">%d 个会话 · %s</span><span class="foot-acts">' % (len(entries), size(total)),
        ibutton('keys', '键盘快捷键（?）', ' data-act="keys"'), THEME_BUTTON, '</span></div></div></aside>',
        '<main><div class="page"><div class="top"><div class="search"><input id="q" type="search" placeholder="搜索全部会话的对话内容，空格分隔多个词">'
        '<kbd>/</kbd></div>', ibutton('refresh', '立刻重读磁盘（R）', ' data-act="refresh"'), '</div>',
        '<div class="meta" id="status"><span id="cnt">%d</span> 个会话 · 更新于 <time id="synced">%s</time>%s</div>'
        % (len(entries), now.strftime('%H:%M:%S'), LIVE),
        '<div id="hits"></div><div id="list">', empty, '\n'.join(out), '</div></div></main></div>', scripts('index', False), '</body></html>'])


def stats_page(sessions, state=''):
    """统计页的骨架：筛选条件在服务端只给出选项，数字和图都由页面脚本向 /api/stats 要来再画。"""
    counts = collections.Counter(s.src for s in sessions)
    ranges = ''.join('<button type="button" data-d="%d">%s</button>' % (d, label)
                     for d, label in ((7, '7 天'), (30, '30 天'), (90, '90 天'), (365, '1 年'), (0, '全部')))
    acct_dd = ('<div class="pick"><span>账号</span><details class="menu acct-dd" id="acct">'
               '<summary title="按账号筛选统计"><span class="ac-cur"><i id="acct-dot" hidden></i>'
               '<span id="acct-name">全部账号</span></span>' + icon('chev') + '</summary>'
               '<div></div></details></div>')
    return ''.join([
        head('统计 · Sessiontool', False), '<body class="stats" data-state="/api/state" data-sig="', state, '">', SPRITE,
        '<div class="shell"><aside><div class="side-head">', sidebar(counts, 'stats'), '</div>',
        '<div class="side-scroll"><div class="side-digest" id="digest"><div class="shimmer"></div></div></div>',
        '<div class="side-bottom"><div class="side-foot">'
        '<span title="订阅用户实际不按 token 付费；无价格的模型可在 ~/.sessiontool/prices.json 补充">按 API 价格估算</span>'
        '<span class="foot-acts">', ibutton('keys', '键盘快捷键（?）', ' data-act="keys"'), THEME_BUTTON,
        '</span></div></div></aside>',
        '<main><div class="page"><div class="st-top"><h1>统计</h1>', LIVE, '</div>'
        '<div class="filters"><div class="seg" id="range" title="时间范围">', ranges, '</div>', acct_dd,
        '<span class="sp"></span><span class="meta" id="span"></span></div>'
        '<div id="st" class="st"><div class="shimmer"></div></div></div></main></div>', scripts('stats', False), '</body></html>'])


def not_found_page():
    return ''.join([
        head('没有这个页面 · Sessiontool', False), '<body>', SPRITE,
        '<main class="errpage"><div class="errcard"><h1>没有这个页面</h1>'
        '<p>会话编号不存在，或对应的记录文件已不在磁盘上。</p>'
        '<a class="back" href="/">← 返回全部会话</a>'
        '</div></main></body></html>',
    ])

# ---------- Markdown 导出 ----------


def session_markdown(s, c):
    who = providers.get(getattr(s, 'src', 'claude')).name
    out = ['# %s\n' % c['title'],
           '%s　·　%s → %s　·　你 %d 条 / %s %d 段\n' % (s.cwd or s.proj, fmt(c['first']), fmt(c['last']), c['n_user'], who, c['n_asst'])]

    def walk(items):
        for it in items:
            k = it['kind']
            if k == 'user':
                out.append('\n---\n\n## 你 %s　%s\n\n%s\n' % ('#%d' % it['n'] if it.get('n') else '', fmt(it['ts']), it['text']))
                if it['imgs']:
                    out.append('（附图 %d 张，未收录）\n' % len(it['imgs']))
            elif k == 'asst':
                out.append('\n### %s　%s\n\n%s\n' % (who, fmt(it['ts']), it['text']))
            elif k == 'think':
                out.append('\n<details><summary>思考过程　%s</summary>\n\n%s\n\n</details>\n' % (fmt(it['ts']), it['text']))
            elif k == 'tools':
                out.append('\n> 工具调用：' + '、'.join('%s（%s）' % (t['name'], t['hint']) if t['hint'] else t['name'] for t in it['tools']) + '\n')
            elif k == 'sent':
                out.append('\n> 发给你的文件：%s%s\n' % ('、'.join(re.split(r'[\\/]', p)[-1] for p, _ in it['files']),
                                                    '（%s）' % it['caption'] if it['caption'] else ''))
            elif k == 'cmd':
                cmdline = (it['cmd'] + ' ' + it['args']).strip()
                cbody = '\n```\n%s\n```\n' % it['out'] if it.get('out') else ''
                out.append('\n> 本地命令：`%s`　%s\n%s' % (cmdline, fmt(it['ts']), cbody))
            elif k == 'note':
                lbl = '子代理消息' if it.get('origin') == 'peer' else '系统通知'
                out.append('\n<details><summary>%s　%s</summary>\n\n```\n%s\n```\n\n</details>\n' % (lbl, fmt(it['ts']), it['text']))
            elif k == 'notice':
                out.append('\n> 提示（%s）：%s\n' % (fmt(it['ts']), it['text']))
            elif k == 'summary':
                out.append('\n<details><summary>上下文压缩摘要　%s</summary>\n\n%s\n\n</details>\n' % (fmt(it['ts']), it['text']))
            elif k == 'fork':
                out.append('\n---\n\n**以上来自原会话，从这里开始是复刻后的内容**\n')
            elif k == 'stop':
                out.append('\n*（你中断了这次回复）*\n')
            elif k == 'branch':
                out.append('\n<details><summary>改写前的旧分支</summary>\n')
                walk(it['items'])
                out.append('\n</details>\n')

    walk(c['items'])
    return ''.join(out)
