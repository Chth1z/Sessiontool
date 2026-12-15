"""极简 Markdown → HTML 渲染器（无第三方依赖，转义所有原始 HTML，防止 XSS）。"""
import re

from .util import esc_html

LIST = re.compile(r'^(\s*)([-*+]|\d+[.)])\s+(.*)')
TASK_RE = re.compile(r'^\[([ xX])\]\s+(.*)', re.S)
TABLE_SEP = re.compile(r'\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?')
CODE_RE = re.compile(r'(`+)(?!`)([^\n]+?)(?<!`)\1(?!`)')
FENCE_OPEN_RE = re.compile(r'^(`{3,}|~{3,})(.*)$')
LINK_RE = re.compile(r'\[([^\]\n]+)\]\(([^)\s]+)\)')
HTTP_RE = re.compile(r'https?://')
BOLD_RE = re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*')
ITALIC_RE = re.compile(r'(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])')
STRIKE_RE = re.compile(r'~~(?=\S)(.+?)(?<=\S)~~')
STASH_RE = re.compile(r'\x00(\d+)\x00')
HEADING_RE = re.compile(r'(#{1,6})\s+(.*)')
HR_RE = re.compile(r'(-{3,}|\*{3,}|_{3,})')
LANG_RE = re.compile(r'[^\w+#.-]')
DIGITS_RE = re.compile(r'\D')
QUOTE_RE = re.compile(r'^\s*>\s?')


def _fmt_emph(s):
    if '*' in s:
        if '**' in s:
            s = BOLD_RE.sub(r'<strong>\1</strong>', s)
        if '*' in s:
            s = ITALIC_RE.sub(r'<em>\1</em>', s)
    if '~~' in s:
        s = STRIKE_RE.sub(r'<del>\1</del>', s)
    return s


def inline(s):
    if not s:
        return ''
    # 绝大多数普通行不含行内 Markdown 记号，直接转义可省去全部正则扫描
    if '`' not in s and '[' not in s and '*' not in s and '~' not in s:
        return esc_html(s, False)
    stashed = []
    if '`' in s:
        def stash_code(m):
            body = m.group(2)
            if len(body) >= 2 and body[0] == ' ' and body[-1] == ' ' and body.strip():
                body = body[1:-1]
            stashed.append('<code>' + esc_html(body, True) + '</code>')
            return '\x00%d\x00' % (len(stashed) - 1)
        s = CODE_RE.sub(stash_code, s.replace('\x00', '') if '\x00' in s else s)
    elif '\x00' in s:
        s = s.replace('\x00', '')
    s = esc_html(s, False)
    if '[' in s and '](' in s:
        def stash_link(m):
            text, url = _fmt_emph(m.group(1)), m.group(2).replace('"', '&quot;')
            if HTTP_RE.match(url):
                html = '<a href="%s" target="_blank" rel="noopener">%s</a>' % (url, text)
            else:
                html = '<span class="flink" title="%s">%s</span>' % (url, text)
            stashed.append(html)
            return '\x00%d\x00' % (len(stashed) - 1)
        s = LINK_RE.sub(stash_link, s)
    s = _fmt_emph(s)
    while stashed and '\x00' in s:
        prev = s
        s = STASH_RE.sub(lambda m: stashed[int(m.group(1))], s)
        if s == prev:
            break
    return s


def _col_aligns(sep_row):
    aligns = []
    for c in cells(sep_row):
        c = c.strip()
        if c.startswith(':') and c.endswith(':'):
            aligns.append(' style="text-align:center"')
        elif c.endswith(':'):
            aligns.append(' style="text-align:right"')
        else:
            aligns.append('')
    return aligns


def _format_code_block(buf, lang):
    if lang.lower() in ('diff', 'patch'):
        colored = []
        for cln in buf:
            e = esc_html(cln, True)
            if cln.startswith('@@'):
                colored.append('<span class="dl-hunk">%s</span>' % e)
            elif cln.startswith('+') and not cln.startswith('+++'):
                colored.append('<span class="dl-add">%s</span>' % e)
            elif cln.startswith('-') and not cln.startswith('---'):
                colored.append('<span class="dl-del">%s</span>' % e)
            else:
                colored.append(e)
        inner = '\n'.join(colored)
    else:
        inner = esc_html('\n'.join(buf), True)
    return '<div class="code"%s><pre><code>%s</code></pre></div>' % (' data-lang="%s"' % lang if lang else '', inner)


def cells(row):
    row = row.strip().replace('\\|', '\x01')
    if row.startswith('|'):
        row = row[1:]
    if row.endswith('|'):
        row = row[:-1]
    return [c.strip().replace('\x01', '|') for c in row.split('|')]


def md(text):
    out, para = [], []
    lines = (text.replace('\r\n', '\n') if '\r' in text else text).split('\n')
    list_match = LIST.match

    def flush():
        if para:
            out.append('<p>' + '<br>'.join(inline(x) for x in para) + '</p>')
            del para[:]

    i, n_lines = 0, len(lines)
    while i < n_lines:
        ln = lines[i]
        st = ln.strip()
        if not st:
            flush()
            i += 1
            continue
        c0 = st[0]
        if c0 in '`~':
            fm = FENCE_OPEN_RE.match(st)
            if fm and (fm.group(1)[0] == '~' or '`' not in fm.group(2)):
                flush()
                fch, flen = fm.group(1)[0], len(fm.group(1))
                lang = LANG_RE.sub('', fm.group(2).strip().split(' ', 1)[0])[:20]
                close_prefix = fch * flen
                buf = []
                i += 1
                while i < n_lines:
                    cst = lines[i].strip()
                    if cst.startswith(close_prefix) and cst.rstrip(fch) == '':
                        break
                    buf.append(lines[i])
                    i += 1
                # 外面包一层，页面脚本在这层上放“复制”按钮；data-lang 用来显示语言
                out.append(_format_code_block(buf, lang))
                i += 1
                continue
        if c0 == '#':
            m = HEADING_RE.match(st)
            if m:
                flush()
                n = min(len(m.group(1)) + 2, 6)
                out.append('<h%d>%s</h%d>' % (n, inline(m.group(2)), n))
                i += 1
                continue
        if c0 in '-*_' and len(st) >= 3 and HR_RE.fullmatch(st):
            flush()
            out.append('<hr>')
            i += 1
            continue
        if '|' in st and i + 1 < n_lines and TABLE_SEP.fullmatch(lines[i + 1].strip() or 'x'):
            flush()
            head = cells(st)
            aligns = _col_aligns(lines[i + 1])
            col_attr = lambda ci: aligns[ci] if ci < len(aligns) else ''
            i += 2
            tparts = ['<div class="tw"><table><thead><tr>',
                      ''.join('<th%s>%s</th>' % (col_attr(ci), inline(c)) for ci, c in enumerate(head)),
                      '</tr></thead><tbody>']
            while i < n_lines and '|' in lines[i] and lines[i].strip():
                row_cells = cells(lines[i])
                tparts.append('<tr>' + ''.join('<td%s>%s</td>' % (col_attr(ci), inline(c)) for ci, c in enumerate(row_cells)) + '</tr>')
                i += 1
            tparts.append('</tbody></table></div>')
            out.append(''.join(tparts))
            continue
        if c0 in '-*+0123456789':
            m = list_match(ln)
            if m:
                flush()
                ordered = m.group(2)[0].isdigit()
                start = DIGITS_RE.sub('', m.group(2)) if ordered else ''
                buf = []
                while i < n_lines:
                    m2 = list_match(lines[i])
                    if m2:
                        buf.append([len(m2.group(1).expandtabs(4)), m2.group(3), m2.group(2)[0].isdigit()])
                    elif lines[i].strip() and lines[i][:1] in ' \t':
                        buf[-1][1] += '\n' + lines[i].strip()
                    else:
                        break
                    i += 1
                base = min(b[0] for b in buf)
                tag = 'ol start="%s"' % start if ordered else 'ul'
                li_parts = []
                for ind, t, is_ord in buf:
                    ml = (ind - base) // 2 * 1.2
                    style = (' style="margin-left:%.1fem"' % ml) if ml > 0 else ' style="margin-left:0.0em"'
                    tm = None if is_ord else TASK_RE.match(t)
                    if tm:
                        chk = ' checked' if tm.group(1).lower() == 'x' else ''
                        tstyle = (' style="margin-left:%.2fem"' % (ml - 1.35)) if ml > 0 else ''
                        li_parts.append('<li class="task"%s><input type="checkbox" disabled%s> %s</li>'
                                        % (tstyle, chk, inline(tm.group(2)).replace('\n', '<br>')))
                    else:
                        li_parts.append('<li%s>%s</li>' % (style, inline(t).replace('\n', '<br>')))
                out.append('<%s>' % tag + ''.join(li_parts) + '</%s>' % tag[:2])
                continue
        if c0 == '>':
            flush()
            buf = []
            while i < n_lines and lines[i].strip().startswith('>'):
                buf.append(QUOTE_RE.sub('', lines[i]))
                i += 1
            out.append('<blockquote>' + md('\n'.join(buf)) + '</blockquote>')
            continue
        para.append(st)
        i += 1
    flush()
    return '\n'.join(out)
