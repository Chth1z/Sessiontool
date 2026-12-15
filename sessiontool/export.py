"""把会话导出成单个文件：自带样式、可离线打开的 HTML，或纯文字的 Markdown。"""
import base64
import json
import os
import re

from . import render
from .details import load_image, load_local_image, load_sent_image, load_tool


_DIFF_CLS = {'@': 'dl-hunk', ' ': 'dl-ctx', '-': 'dl-del', '+': 'dl-add'}


def _render_diff(df):
    lines = df.get('lines') or ()
    rows = []
    for kind, text, old_no, new_no in lines:
        cls = _DIFF_CLS.get(kind, 'dl-ctx')
        sign = '' if kind == '@' else kind
        rows.append('<div class="dl %s"><span class="dn">%s</span><span class="dn">%s</span>'
                    '<span class="ds">%s</span><code>%s</code></div>'
                    % (cls, render.esc(old_no) if old_no != '' else '', render.esc(new_no) if new_no != '' else '',
                       render.esc(sign), render.esc(text)))
    stats_bits = []
    op = df.get('op')
    if op == 'add':
        stats_bits.append('<span class="badge">新增</span>')
    elif op == 'delete':
        stats_bits.append('<span class="badge err">删除</span>')
    if df.get('added'):
        stats_bits.append('<b class="da">+%d</b>' % df['added'])
    if df.get('removed'):
        stats_bits.append('<b class="dr">-%d</b>' % df['removed'])
    raw_diff = '\n'.join((txt if k == '@' else k + txt) for k, txt, _, _ in lines)
    if raw_diff:
        stats_bits.append('<button type="button" class="ib sm" title="复制 Diff" aria-label="复制 Diff" '
                          'data-copy="%s" data-copied=" Diff">%s</button>' % (render.esc(raw_diff), render.icon('copy')))
    path = df.get('path') or ''
    has_ln = any((o not in ('', None)) or (n not in ('', None)) for _, _, o, n in lines)
    cls = 'diff' if has_ln else 'diff no-ln'
    return ('<div class="%s"><div class="diff-h"><span class="diff-p" title="%s">%s</span>'
            '<span class="diff-s">%s</span></div><div class="diff-b">%s</div></div>'
            % (cls, render.esc(path), render.esc(path or '变更'), ''.join(stats_bits), ''.join(rows)))


def _code_box(text, err=False):
    cls = ' class="err"' if err else ''
    return '<div class="code"><pre%s>%s</pre></div>' % (cls, render.esc(text))


class StandaloneMode:
    """导出用：工具详情直接写进页面，图片内嵌。"""
    standalone = True

    def __init__(self, index, sources, images=False, limit=20000):
        self.index, self.sources = index, sources
        self.images = images        # 是否内嵌工具截图（体积大）；你自己发的图片总是内嵌
        self.limit = limit

    def _uri(self, loaded):
        return 'data:%s;base64,%s' % (loaded[1], base64.b64encode(loaded[0]).decode('ascii')) if loaded else ''

    def image(self, ref):
        return self._uri(load_image(self.index, ref))

    def shot(self, ref):
        return self._uri(load_image(self.index, ref)) if self.images else ''

    def local(self, path):
        return self._uri(load_local_image(self.sources, path)) if self.images else ''

    def sent(self, ref, path):
        return self._uri(load_sent_image(self.index, ref)) if self.images else ''

    def agent(self, agent_id):
        return ''

    def agent_label(self, agent_id):
        return ''

    def tool_attrs(self, t):
        return ''

    def _cut(self, s):
        return s if len(s) <= self.limit else s[:self.limit] + '\n…（已截断，共 %d 字符）' % len(s)

    def tool_body(self, t):
        d = load_tool(self.index, self.sources, t['use'], t['res'])
        out = []
        skip = set(d.get('diff_keys') or ())
        for df in d.get('diffs') or ():
            out.append(_render_diff(df))
        inp = d['input']
        if isinstance(inp, dict):
            for k, v in inp.items():
                if k in skip or v is None:
                    continue
                s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=2)
                if len(s) < 90 and '\n' not in s:
                    out.append('<div class="kv"><span class="k">%s</span><span class="v">%s</span></div>' % (render.esc(k), render.esc(s)))
                else:
                    out.append('<div class="k">%s</div>%s' % (render.esc(k), _code_box(self._cut(s))))
        elif inp is not None:
            out.append(_code_box(self._cut(json.dumps(inp, ensure_ascii=False, indent=2))))
        text = d['full'] or d['result']
        if text:
            out.append('<div class="k">%s</div>%s' % ('输出（失败）' if d['error'] else '输出',
                                                      _code_box(self._cut(text), err=d['error'])))
        # 截图在工具调用下方的缩略图里（带 --images 导出时），这里只说明没带的情况
        n = len(d['images']) + len(d['local_images'])
        if n and not self.images:
            out.append('<div class="k">（%d 张截图未导出，导出时加 --images 可包含）</div>' % n)
        return '<div class="tc">%s</div>' % ''.join(out)


def export_html(catalog, s, images=False):
    c = catalog.content(s)
    info = catalog.info(s)
    collab = catalog.collab(s) if info.get('collab_summary') else None
    parent = (s.parent.page, catalog.summary(s.parent)['title']) if s.parent else None
    return render.session_page(s, c, StandaloneMode(catalog.index, catalog.sources, images), parent, info=info, collab=collab)


def export_markdown(catalog, s):
    return render.session_markdown(s, catalog.content(s))


def safe_name(title, page):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', title).strip()[:60].strip(' .')
    return '%s_%s' % (name or '会话', page)


def export_to(catalog, s, folder, fmt='html', images=False):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, safe_name(catalog.summary(s)['title'], s.page) + '.' + fmt)
    text = export_markdown(catalog, s) if fmt == 'md' else export_html(catalog, s, images)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    return path
