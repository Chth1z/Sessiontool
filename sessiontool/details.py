"""按需从原始记录里取大块内容：工具的完整输入输出、图片。

引用格式是 "文件编号.行偏移.块下标"（工具结果里的图片再加一级下标），都来自索引，
所以只能取到会话记录里已有的内容。各来源通过 providers 适配器统一转换成相同块结构后再取。
"""
import base64
import difflib
import os
import re

from . import providers
from .claude import LOCAL_IMAGE
from .util import flatten_result, is_base64_image

PERSISTED = re.compile(r'Full output saved to: ([^\r\n]+)')
MAX_TEXT = 2_000_000
MAX_IMAGE = 64 * 1024 * 1024
MAX_B64_LEN = (MAX_IMAGE * 4 // 3) + 64
MAX_DIFF_LINES = 800
HUNK_HDR_RE = re.compile(r'^@@\s*-(\d+)(?:,\d+)?\s*\+(\d+)(?:,\d+)?\s*@@')
INLINE_PATCH_RE = re.compile(r'\*\*\* Begin Patch[\s\S]*?\*\*\* End Patch')
PURE_PATCH_JS_RE = re.compile(r'^\s*(?:await\s+)?(?:tools\.)?apply_patch\s*\([\s\S]*\)\s*;?\s*$')
JS_ESC_RE = re.compile(r'\\([nrt\'"`\\])')
JS_ESC_MAP = {'n': '\n', 'r': '\r', 't': '\t', "'": "'", '"': '"', '`': '`', '\\': '\\'}
IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp'}


def _cap_diff_lines(lines, limit=MAX_DIFF_LINES):
    if len(lines) <= limit:
        return lines
    omitted = len(lines) - limit
    return lines[:limit] + [['@', '… 其余 %d 行已省略' % omitted, '', '']]


def _diff_pair(old_text, new_text, start_line=1):
    """计算单段修改的 (added, removed, lines)，每项为 [kind, text, old_no, new_no]。"""
    old_s = old_text if isinstance(old_text, str) else ''
    new_s = new_text if isinstance(new_text, str) else ''
    old_lines = old_s.splitlines()
    new_lines = new_s.splitlines()
    base = start_line if isinstance(start_line, int) and not isinstance(start_line, bool) and start_line >= 1 else 1
    if not old_lines and not new_lines:
        return 0, 0, []
    if not old_lines:
        return len(new_lines), 0, [['+', ln, '', base + i] for i, ln in enumerate(new_lines)]
    if not new_lines:
        return 0, len(old_lines), [['-', ln, base + i, ''] for i, ln in enumerate(old_lines)]
    if old_lines == new_lines:
        return 0, 0, [[' ', ln, base + i, base + i] for i, ln in enumerate(old_lines[:6])]

    # 超大文本退化为 O(N) 首尾公共行裁剪，防止 SequenceMatcher 在极端万行输入上出现二次方耗时
    if len(old_lines) + len(new_lines) > 4000:
        pre = 0
        max_pre = min(len(old_lines), len(new_lines))
        while pre < max_pre and old_lines[pre] == new_lines[pre]:
            pre += 1
        suf = 0
        max_suf = min(len(old_lines) - pre, len(new_lines) - pre)
        while suf < max_suf and old_lines[len(old_lines) - 1 - suf] == new_lines[len(new_lines) - 1 - suf]:
            suf += 1
        c0 = max(0, pre - 3)
        old_end = len(old_lines) - suf
        new_end = len(new_lines) - suf
        c1_old = min(len(old_lines), old_end + 3)
        out = []
        if c0 > 0 or base > 1:
            out.append(['@', '@@ -%d,%d +%d,%d @@' % (base + c0, c1_old - c0, base + c0, (new_end - c0) + (c1_old - old_end)), '', ''])
        for k in range(c0, pre):
            out.append([' ', old_lines[k], base + k, base + k])
        for k in range(pre, old_end):
            out.append(['-', old_lines[k], base + k, ''])
        for k in range(pre, new_end):
            out.append(['+', new_lines[k], '', base + k])
        for off_k, k in enumerate(range(old_end, c1_old)):
            out.append([' ', old_lines[k], base + k, base + new_end + off_k])
        return new_end - pre, old_end - pre, out

    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    groups = list(sm.get_grouped_opcodes(3))
    out, added, removed = [], 0, 0
    multi = len(groups) > 1
    for g in groups:
        i1_0, i2_end = g[0][1], g[-1][2]
        j1_0, j2_end = g[0][3], g[-1][4]
        if multi or i1_0 > 0 or j1_0 > 0 or base > 1:
            out.append(['@', '@@ -%d,%d +%d,%d @@' % (base + i1_0, i2_end - i1_0, base + j1_0, j2_end - j1_0), '', ''])
        for tag, i1, i2, j1, j2 in g:
            if tag == 'equal':
                for k, ln in enumerate(old_lines[i1:i2]):
                    out.append([' ', ln, base + i1 + k, base + j1 + k])
            else:
                if tag in ('replace', 'delete'):
                    for k, ln in enumerate(old_lines[i1:i2]):
                        removed += 1
                        out.append(['-', ln, base + i1 + k, ''])
                if tag in ('replace', 'insert'):
                    for k, ln in enumerate(new_lines[j1:j2]):
                        added += 1
                        out.append(['+', ln, '', base + j1 + k])
    return added, removed, out


def _make_diff_entry(path, op, added, removed, lines):
    return {'path': path, 'op': op, 'added': added, 'removed': removed, 'lines': _cap_diff_lines(lines)}


def _parse_apply_patch(patch_text):
    """解析 Codex apply_patch 补丁正文 → [diff_entry, ...]。"""
    if not isinstance(patch_text, str) or '*** ' not in patch_text:
        return []
    entries = []
    cur = None
    old_no = new_no = 1
    has_ln = False

    def flush():
        nonlocal cur
        if cur is not None:
            entries.append(_make_diff_entry(cur['path'], cur['op'], cur['added'], cur['removed'], cur['lines']))
            cur = None

    for raw_ln in patch_text.splitlines():
        if raw_ln.startswith('*** Begin Patch') or raw_ln.startswith('*** End Patch') or raw_ln.startswith('*** End of File'):
            if raw_ln.startswith('*** End Patch'):
                flush()
            continue
        if raw_ln.startswith('*** Update File:'):
            flush()
            cur = {'path': raw_ln[16:].strip(), 'op': 'update', 'added': 0, 'removed': 0, 'lines': []}
            old_no = new_no = 1
            has_ln = False
            continue
        if raw_ln.startswith('*** Add File:'):
            flush()
            cur = {'path': raw_ln[13:].strip(), 'op': 'add', 'added': 0, 'removed': 0, 'lines': []}
            old_no = new_no = 1
            has_ln = True
            continue
        if raw_ln.startswith('*** Delete File:'):
            flush()
            cur = {'path': raw_ln[16:].strip(), 'op': 'delete', 'added': 0, 'removed': 0, 'lines': []}
            old_no = new_no = 1
            has_ln = True
            continue
        if cur is None:
            continue
        if raw_ln.startswith('*** Move to:'):
            dest = raw_ln[12:].strip()
            if dest and dest != cur['path']:
                cur['path'] = '%s → %s' % (cur['path'], dest)
            continue
        if cur['op'] == 'add':
            txt = raw_ln[1:] if raw_ln.startswith('+') else raw_ln
            cur['added'] += 1
            cur['lines'].append(['+', txt, '', new_no])
            new_no += 1
        elif cur['op'] == 'delete':
            txt = raw_ln[1:] if raw_ln.startswith('-') else raw_ln
            cur['removed'] += 1
            cur['lines'].append(['-', txt, old_no, ''])
            old_no += 1
        elif raw_ln.startswith('@@'):
            m = HUNK_HDR_RE.match(raw_ln)
            if m:
                old_no, new_no, has_ln = int(m.group(1)), int(m.group(2)), True
            else:
                has_ln = False
            if raw_ln.strip() != '@@' or cur['lines']:
                cur['lines'].append(['@', raw_ln, '', ''])
        elif raw_ln.startswith('+'):
            cur['added'] += 1
            cur['lines'].append(['+', raw_ln[1:], '', new_no if has_ln else ''])
            if has_ln:
                new_no += 1
        elif raw_ln.startswith('-'):
            cur['removed'] += 1
            cur['lines'].append(['-', raw_ln[1:], old_no if has_ln else '', ''])
            if has_ln:
                old_no += 1
        elif raw_ln.startswith('\\'):
            continue
        else:
            txt = raw_ln[1:] if raw_ln.startswith(' ') else raw_ln
            cur['lines'].append([' ', txt, old_no if has_ln else '', new_no if has_ln else ''])
            if has_ln:
                old_no += 1
                new_no += 1
    flush()
    return entries


def _extract_js_patches(code):
    if not isinstance(code, str) or '*** ' not in code:
        return []
    out = []
    for m in INLINE_PATCH_RE.finditer(code):
        chunk = m.group(0)
        if '\n' not in chunk and '\\n' in chunk:
            chunk = JS_ESC_RE.sub(lambda x: JS_ESC_MAP.get(x.group(1), x.group(0)), chunk)
        out.extend(_parse_apply_patch(chunk))
    return out


def _multi_hunk_entry(path, chunks):
    """合并同一文件的多处片段修改为单个 diff_entry。chunks: [(old_str, new_str, start_line), ...]"""
    all_lines, tot_add, tot_rem = [], 0, 0
    valid = [(o, n, st) for o, n, st in chunks if isinstance(o, str) or isinstance(n, str)]
    for idx, (o, n, st) in enumerate(valid, 1):
        a, r, lns = _diff_pair(o, n, start_line=st or 1)
        if not lns:
            continue
        if len(valid) > 1 and (not lns or lns[0][0] != '@'):
            all_lines.append(['@', '@@ 片段 %d/%d @@' % (idx, len(valid)), '', ''])
        elif len(valid) > 1 and lns[0][0] == '@':
            lns[0][1] = '%s 片段 %d/%d' % (lns[0][1], idx, len(valid))
        tot_add += a
        tot_rem += r
        all_lines.extend(lns)
    if not all_lines and not tot_add and not tot_rem:
        return None
    return _make_diff_entry(path, 'update', tot_add, tot_rem, all_lines)


def build_tool_diffs(name, inp):
    """从三来源编辑类工具输入提取结构化 (diffs, diff_keys)；非编辑工具返回 ([], [])。"""
    if not isinstance(inp, dict):
        return [], []

    # 1) Codex apply_patch 与内联 exec / js 补丁
    if name == 'apply_patch':
        raw_p = inp.get('input') if isinstance(inp.get('input'), str) else inp.get('patch')
        key_p = 'input' if isinstance(inp.get('input'), str) else ('patch' if isinstance(inp.get('patch'), str) else '')
        diffs = _parse_apply_patch(raw_p)
        return (diffs, [key_p]) if diffs and key_p else ([], [])
    if name in ('exec', 'js'):
        key_c = 'code' if isinstance(inp.get('code'), str) else ('input' if isinstance(inp.get('input'), str) else '')
        code = inp.get(key_c) if key_c else ''
        diffs = _extract_js_patches(code)
        if diffs:
            consumed = [key_c] if PURE_PATCH_JS_RE.match(code) else []
            return diffs, consumed

    # 2) Claude Edit / MultiEdit / Write
    if name == 'Edit' and ('old_string' in inp or 'new_string' in inp):
        path = str(inp.get('file_path') or '')
        old_s, new_s = inp.get('old_string') or '', inp.get('new_string') or ''
        a, r, lns = _diff_pair(old_s, new_s)
        if lns:
            op = 'add' if not old_s and new_s else 'update'
            keys = [k for k in ('file_path', 'old_string', 'new_string') if k in inp]
            return [_make_diff_entry(path, op, a, r, lns)], keys
    if name == 'MultiEdit' and isinstance(inp.get('edits'), list):
        path = str(inp.get('file_path') or '')
        chunks = [(e.get('old_string'), e.get('new_string'), 1) for e in inp['edits'] if isinstance(e, dict)]
        entry = _multi_hunk_entry(path, chunks)
        if entry:
            return [entry], [k for k in ('file_path', 'edits') if k in inp]
    if name == 'Write' and isinstance(inp.get('content'), str):
        path = str(inp.get('file_path') or '')
        a, r, lns = _diff_pair('', inp['content'])
        return [_make_diff_entry(path, 'add', a, r, lns)], [k for k in ('file_path', 'content') if k in inp]

    # 3) Gemini edit_file / replace_file_content / multi_replace_file_content / write_file / write_to_file
    if name == 'edit_file':
        path = str(inp.get('Path') or '')
        chunks, used = [], []
        if 'Path' in inp:
            used.append('Path')
        if isinstance(inp.get('Edits'), list):
            chunks.extend((e.get('Target'), e.get('Replacement'), 1) for e in inp['Edits'] if isinstance(e, dict))
            used.append('Edits')
        elif 'Target' in inp or 'Replacement' in inp:
            chunks.append((inp.get('Target'), inp.get('Replacement'), 1))
            used.extend(k for k in ('Target', 'Replacement') if k in inp)
        entry = _multi_hunk_entry(path, chunks)
        if entry:
            return [entry], used
    if name == 'replace_file_content' and ('TargetContent' in inp or 'ReplacementContent' in inp):
        pkey = 'TargetFile' if 'TargetFile' in inp else ('Path' if 'Path' in inp else '')
        path = str(inp.get(pkey) or '') if pkey else ''
        st = inp.get('StartLine') if isinstance(inp.get('StartLine'), int) and not isinstance(inp.get('StartLine'), bool) else 1
        a, r, lns = _diff_pair(inp.get('TargetContent'), inp.get('ReplacementContent'), start_line=st)
        if lns:
            used = ([pkey] if pkey else []) + [k for k in ('TargetContent', 'ReplacementContent') if k in inp]
            return [_make_diff_entry(path, 'update', a, r, lns)], used
    if name == 'multi_replace_file_content':
        pkey = 'TargetFile' if 'TargetFile' in inp else ('Path' if 'Path' in inp else '')
        path = str(inp.get(pkey) or '') if pkey else ''
        ckey = 'ReplacementChunks' if isinstance(inp.get('ReplacementChunks'), list) else (
            'Edits' if isinstance(inp.get('Edits'), list) else '')
        if ckey:
            chunks = [(c.get('TargetContent', c.get('Target')), c.get('ReplacementContent', c.get('Replacement')),
                       c.get('StartLine') if isinstance(c.get('StartLine'), int) and not isinstance(c.get('StartLine'), bool) else 1)
                      for c in inp[ckey] if isinstance(c, dict)]
            entry = _multi_hunk_entry(path, chunks)
            if entry:
                return [entry], ([pkey] if pkey else []) + [ckey]
    if name in ('write_file', 'write_to_file'):
        pkey = 'TargetFile' if 'TargetFile' in inp else ('Path' if 'Path' in inp else '')
        ckey = 'CodeContent' if isinstance(inp.get('CodeContent'), str) else (
            'Content' if isinstance(inp.get('Content'), str) else '')
        if ckey:
            path = str(inp.get(pkey) or '') if pkey else ''
            a, r, lns = _diff_pair('', inp[ckey])
            op = 'update' if inp.get('Append') else 'add'
            return [_make_diff_entry(path, op, a, r, lns)], ([pkey] if pkey else []) + [ckey]

    return [], []


def parse_ref(ref, parts=(3,)):
    try:
        nums = [int(x) for x in ref.split('.')]
    except (ValueError, AttributeError):
        return None
    return nums if len(nums) in parts and all(n >= 0 for n in nums) else None


def block(index, ref, parts=(3,)):
    nums = parse_ref(ref, parts)
    if not nums:
        return None, None
    d, src = index.raw(nums[0], nums[1])
    content = providers.get(src).content(d if isinstance(d, dict) else {})
    if not isinstance(content, list) or nums[2] >= len(content) or not isinstance(content[nums[2]], dict):
        return None, nums
    return content[nums[2]], nums


def _inside(roots, path):
    """确认 path 是存在于任一 roots 根目录之内的常规文件，防止路径穿越。"""
    real = os.path.realpath(path)
    if not os.path.isfile(real):
        return None
    for base in roots:
        root = os.path.realpath(base)
        try:
            if os.path.commonpath([real, root]) == root:
                return real
        except ValueError:
            continue
    return None


def inside_tool_results(sources, path):
    """只允许读会话记录目录下 tool-results 文件夹里的文件。"""
    real = _inside((sources.root,), path)
    return real if real and os.path.basename(os.path.dirname(real)) == 'tool-results' else None


def inside_gemini(sources, path):
    """只允许读 Gemini（Antigravity）数据目录里的媒体文件。"""
    return _inside([d for d, _ in sources.gemini_dirs()], path)


def _read_bounded_image(path, media):
    try:
        if os.path.getsize(path) > MAX_IMAGE:
            return None
        with open(path, 'rb') as f:
            data = f.read(MAX_IMAGE + 1)
        return (data, media) if len(data) <= MAX_IMAGE else None
    except OSError:
        return None


def load_tool(index, sources, use_ref, res_ref=None):
    """→ {name, input, result, error, images, local_images, full, diffs, diff_keys}。images 是图片引用，local_images 是磁盘路径。"""
    out = {'name': '', 'input': None, 'result': None, 'error': False, 'images': [], 'local_images': [], 'full': None,
           'diffs': [], 'diff_keys': []}
    use, _ = block(index, use_ref)
    if use and use.get('type') == 'tool_use':
        out['name'], out['input'] = use.get('name') or '', use.get('input')
        out['diffs'], out['diff_keys'] = build_tool_diffs(out['name'], out['input'])
    res, _ = block(index, res_ref) if res_ref else (None, None)
    if res and res.get('type') == 'tool_result':
        text, images = flatten_result(res.get('content'))
        out['error'] = bool(res.get('is_error'))
        out['images'] = ['%s.%d' % (res_ref, j) for j in images]
        m = PERSISTED.search(text)
        if m:
            path = inside_tool_results(sources, m.group(1).strip())
            if path:
                try:
                    with open(path, encoding='utf-8', errors='replace') as f:
                        out['full'] = f.read(MAX_TEXT)
                except OSError:
                    pass
        for m in LOCAL_IMAGE.finditer(text):
            path = inside_tool_results(sources, m.group(1).strip())
            if path and path not in out['local_images']:
                out['local_images'].append(path)
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT] + '\n…（过长，已截断）'
        out['result'] = text
    return out


def load_image(index, ref):
    """→ (字节, 媒体类型) 或 None。"""
    blk, nums = block(index, ref, parts=(3, 4))
    if blk is None:
        return None
    if len(nums) == 4:
        inner = blk.get('content')
        if not isinstance(inner, list) or nums[3] >= len(inner) or not isinstance(inner[nums[3]], dict):
            return None
        blk = inner[nums[3]]
    if blk.get('type') != 'image':
        return None
    src = blk.get('source') or {}
    if is_base64_image(blk):
        if len(src['data']) > MAX_B64_LEN:
            return None
        try:
            data = base64.b64decode(src['data'])
        except ValueError:
            return None
        if len(data) > MAX_IMAGE:
            return None
        media = src.get('media_type') or 'image/png'
        return data, (media if media in IMAGE_TYPES.values() else 'image/png')
    if src.get('type') == 'file' and isinstance(src.get('path'), str):
        real = inside_gemini(index.sources, src['path'])
        if not real:
            return None
        media = src.get('media_type')
        if media not in IMAGE_TYPES.values():
            media = IMAGE_TYPES.get(os.path.splitext(real)[1].lower())
        return _read_bounded_image(real, media) if media else None
    return None


def load_sent_image(index, ref):
    """SendUserFile 发给你的图片。引用是 "文件.偏移.块.第几个文件"，路径取自记录本身，不接受外部传入。"""
    blk, nums = block(index, ref, parts=(4,))
    if blk is None or blk.get('type') != 'tool_use' or blk.get('name') != 'SendUserFile':
        return None
    files = (blk.get('input') or {}).get('files')
    if not isinstance(files, list) or nums[3] >= len(files) or not isinstance(files[nums[3]], str):
        return None
    path = files[nums[3]]
    media = IMAGE_TYPES.get(os.path.splitext(path)[1].lower())
    if not media or not os.path.isfile(path):
        return None
    return _read_bounded_image(path, media)


def load_local_image(sources, path):
    real = inside_tool_results(sources, path)
    media = IMAGE_TYPES.get(os.path.splitext(real or '')[1].lower())
    if not real or not media:
        return None
    return _read_bounded_image(real, media)
