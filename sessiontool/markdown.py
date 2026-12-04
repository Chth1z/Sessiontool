"""极简 Markdown → HTML 渲染器（无第三方依赖，转义所有原始 HTML，防止 XSS）。"""
import re

LIST = re.compile(r'^(\s*)([-*+]|\d+[.)])\s+(.*)')
TABLE_SEP = re.compile(r'\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?')
CODE_RE = re.compile(r'`([^`\n]+)`')
LINK_RE = re.compile(r'\[([^\]\n]+)\]\(([^)\s]+)\)')
HTTP_RE = re.compile(r'https?://')
BOLD_RE = re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*')
ITALIC_RE = re.compile(r'(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])')
STASH_RE = re.compile(r'\x00(\d+)\x00')
HEADING_RE = re.compile(r'(#{1,6})\s+(.*)')
HR_RE = re.compile(r'(-{3,}|\*{3,}|_{3,})')
LANG_RE = re.compile(r'[^\w+#.-]')
DIGITS_RE = re.compile(r'\D')
QUOTE_RE = re.compile(r'^\s*>\s?')


def _link_repl(m):
    text, url = m.group(1), m.group(2).replace('"', '&quot;')
    if HTTP_RE.match(url):
        return '<a href="%s" target="_blank" rel="noopener">%s</a>' % (url, text)
    return '<span class="flink" title="%s">%s</span>' % (url, text)


def _esc_text(s):
    if '&' in s:
        s = s.replace('&', '&amp;')
    if '<' in s:
        s = s.replace('<', '&lt;')
    if '>' in s:
        s = s.replace('>', '&gt;')
    return s


def _esc_code(s):
    if '&' in s:
        s = s.replace('&', '&amp;')
    if '<' in s:
        s = s.replace('<', '&lt;')
    if '>' in s:
        s = s.replace('>', '&gt;')
    if '"' in s:
        s = s.replace('"', '&quot;')
    if "'" in s:
        s = s.replace("'", '&#x27;')
    return s


def inline(s):
    if not s:
        return ''
    # 绝大多数普通行不含行内 Markdown 记号，直接转义可省去全部正则扫描
    if '`' not in s and '[' not in s and '*' not in s:
        return _esc_text(s)
    codes = []
    if '`' in s:
        def stash(m):
            codes.append('<code>' + _esc_code(m.group(1)) + '</code>')
            return '\x00%d\x00' % (len(codes) - 1)
        s = CODE_RE.sub(stash, s.replace('\x00', '') if '\x00' in s else s)
    s = _esc_text(s)
    if '[' in s and '](' in s:
        s = LINK_RE.sub(_link_repl, s)
    if '*' in s:
        if '**' in s:
            s = BOLD_RE.sub(r'<strong>\1</strong>', s)
        if '*' in s:
            s = ITALIC_RE.sub(r'<em>\1</em>', s)
    if codes:
        s = STASH_RE.sub(lambda m: codes[int(m.group(1))], s)
    return s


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
        if c0 == '`' and st.startswith('```'):
            flush()
            lang = LANG_RE.sub('', st[3:].strip().split(' ', 1)[0])[:20]
            buf = []
            i += 1
            while i < n_lines and not lines[i].strip().startswith('```'):
                buf.append(lines[i])
                i += 1
            # 外面包一层，页面脚本在这层上放“复制”按钮；data-lang 用来显示语言
            out.append('<div class="code"%s><pre><code>%s</code></pre></div>'
                       % (' data-lang="%s"' % lang if lang else '', _esc_code('\n'.join(buf))))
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
            i += 2
            tparts = ['<div class="tw"><table><thead><tr>',
                      ''.join('<th>%s</th>' % inline(c) for c in head),
                      '</tr></thead><tbody>']
            while i < n_lines and '|' in lines[i] and lines[i].strip():
                tparts.append('<tr>' + ''.join('<td>%s</td>' % inline(c) for c in cells(lines[i])) + '</tr>')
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
                        buf.append([len(m2.group(1).expandtabs(4)), m2.group(3)])
                    elif lines[i].strip() and lines[i][:1] in ' \t':
                        buf[-1][1] += '\n' + lines[i].strip()
                    else:
                        break
                    i += 1
                base = min(b[0] for b in buf)
                tag = 'ol start="%s"' % start if ordered else 'ul'
                out.append('<%s>' % tag + ''.join(
                    '<li style="margin-left:%.1fem">%s</li>' % ((ind - base) // 2 * 1.2, inline(t).replace('\n', '<br>'))
                    for ind, t in buf) + '</%s>' % tag[:2])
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
