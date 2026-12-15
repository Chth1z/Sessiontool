"""Codex 的会话记录：~/.codex/sessions/年/月/日/rollout-<时间>-<线程 ID>.jsonl，一行一个事件。

整理成和 Claude Code 记录一样的形状（kind + 块列表），后面的合并、渲染、搜索、按需取内容都不必分两套：
- 读模型实际看到的那一路（response_item）：用户和助手的消息、推理摘要、工具调用和输出；
- event_msg 大多是给界面的副本，只取用量（token_count）和中断（turn_aborted）；
- turn_context 记着当前的模型和推理强度，之后的用量都记在它们名下。
新版本的模型写一段 JavaScript（exec 工具）去调别的工具，这时按它实际调的工具起名、取提示。
"""
import json
import os
import re

from .util import (
    UUID_RE, compact_line, is_opaque_cipher, norm_plan_status,
    tool_hint, tool_search_text, trim_peer_text, url_domain,
)

TS_KEY = 'timestamp'
CALLS = ('function_call', 'custom_tool_call', 'local_shell_call', 'web_search_call', 'tool_search_call', 'image_generation_call')
OUTPUTS = ('function_call_output', 'custom_tool_call_output', 'tool_search_output')
EDIT_TOOLS = ('apply_patch',)
# 应用塞进用户消息的上下文：仅匹配已知系统注入标签（*_context、* instructions、collaboration_mode 等），绝不误删用户粘贴的 HTML/XML/SVG
INJECTED_TAGS = (
    r'(?:[\w-]+(?:[\s_-]+instructions|[_-]context)'
    r'|collaboration_mode|subagent_notification|turn_aborted|system[-_]reminder'
    r'|local-command-(?:caveat|stdout|stderr))'
)
INJECTED = re.compile(r'^\s*<(' + INJECTED_TAGS + r')(?:\s[^>]*)?>.*</\1>\s*$', re.S)
INJECTED_INLINE = re.compile(r'\s*<(' + INJECTED_TAGS + r')(?:\s[^>]*)?>.*?</\1>\s*', re.S)
AGENTS = re.compile(r'^\s*# AGENTS\.md instructions for ')
AGENTS_BLK = re.compile(r'^\s*# AGENTS\.md instructions for [^\n]*\n<INSTRUCTIONS>.*?</INSTRUCTIONS>\s*', re.S)
FILES_MENTIONED_RE = re.compile(r'(?:^|\n)[ \t]*# Files mentioned by the user:.*?\n## My request(?:\s+for\s+Codex)?:\s*\n?', re.S)
FILES_ONLY_RE = re.compile(r'^\s*# Files mentioned by the user:(?:\r?\n(?:[ \t]*[-*#].*|[ \t]+.*|))*\s*$')
QUESTION_REPLY_RE = re.compile(r'<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>', re.S)
APPROVED_PREFIX = re.compile(r'^\s*Approved command prefix saved:')
IMAGE_TAG = re.compile(r'^\s*</?image\b[^>]*>\s*$')
IMAGE_LINE_RE = re.compile(r'(?m)^[ \t]*</?image\b[^>]*>[ \t]*\r?\n?')
PATCH_FILE_RAW = re.compile(r'\*\*\* (?:Add|Update|Delete) File: ([^\r\n]+)')
PATCH_FILE_JS = re.compile(r'\*\*\* (?:Add|Update|Delete) File: ((?:\\(?![nrt"\'`])|[^\r\n"\'`\\])+)')
JS_CMD = re.compile(r'\bcmd\s*:\s*(?:"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'|`([^`\n]*)`)')
JS_TOOL = re.compile(r'\btools\.(\w+)\s*\(')
JS_SPAWN = re.compile(r'\b(?:tools\.spawn_agent|spawn)\s*\(')
SHELL_FLAGS = ('-lc', '-c', '-Command', '-command', '/c', '/C')
STEM_UUID_RE = re.compile(r'(?<![0-9a-f])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-f])', re.I)
AGENT_ENV_RE = re.compile(
    r'^\s*Message Type:\s*([A-Za-z0-9_-]+)\s*\r?\n'
    r'(?:Task name:[^\n]*\r?\n)?'
    r'(?:Sender:[^\n]*\r?\n)?'
    r'Payload:[ \t]*\r?\n?'
)


def agent_label(apath='', nickname='', role=''):
    """子代理显示名：优先采用用户自定义 agent_path 末段名（如 /root/desktop_2 → desktop_2），缺失时回退昵称与角色。"""
    p = str(apath or '').strip().rstrip('/')
    leaf = p.rsplit('/', 1)[-1].strip() if p else ''
    if leaf and leaf.lower() != 'root':
        return leaf
    return str(nickname or '').strip() or str(role or '').strip()


def clean_approval(val):
    """审批策略归一化：兼容字符串（never/on-request）和新版 JSON 对象（{"granular": ...}）。"""
    if isinstance(val, dict):
        if 'granular' in val:
            return 'granular'
        return next((str(k) for k in val), '')
    if not isinstance(val, str):
        return ''
    s = val.strip()
    if s.startswith('{'):
        try:
            d = json.loads(s)
        except ValueError:
            return s
        if isinstance(d, dict):
            return clean_approval(d)
    return s


def _fmt_ms(ms):
    if not isinstance(ms, (int, float)) or ms <= 0:
        return ''
    return ('%.1fs' % (ms / 1000)).replace('.0s', 's') if ms >= 1000 else '%dms' % int(ms)


def file_cli(path):
    """rollout-<时间>-<线程 ID>[_<分段 ID>].jsonl → 线程 ID。"""
    stem = os.path.splitext(os.path.basename(path))[0]
    uuids = STEM_UUID_RE.findall(stem)
    return uuids[0].lower() if uuids else stem[-36:]


def init_file_ctx(ctx, path):
    stem = os.path.splitext(os.path.basename(path))[0]
    uuids = STEM_UUID_RE.findall(stem)
    if len(uuids) >= 2:
        ctx.setdefault('seg', uuids[1].lower())


def skip_line_bytes(line):
    """安全字节预跳过：跳过无副作用的高频 event_msg（如 item_completed）与无可读文本的纯密文 reasoning 行。"""
    head = line[:160]
    if b'"event_msg"' in head:
        return (b'"token_count"' not in line
                and b'"turn_aborted"' not in line
                and b'"thread_settings_applied"' not in line)
    if b'"reasoning"' in head and b'"response_item"' in head:
        return b'"text"' not in line
    return False


def _format_question_reply(m):
    raw = m.group(1).strip()
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw
    items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    pairs = []
    for it in items:
        if not isinstance(it, dict):
            continue
        q = str(it.get('question') or it.get('header') or it.get('id') or '').strip()
        ans = it.get('answer')
        if isinstance(ans, list):
            a_str = '、'.join(str(x).strip() for x in ans if x is not None and str(x).strip())
        else:
            a_str = str(ans if ans is not None else '').strip()
        if q and a_str:
            pairs.append((q, a_str))
        elif a_str or q:
            pairs.append(('', a_str or q))
    if not pairs:
        return ''
    if len(pairs) == 1:
        q, a_str = pairs[0]
        return ('%s\n%s' % (q, a_str)) if q else a_str
    out = []
    for q, a_str in pairs:
        if not q:
            out.append('- ' + a_str)
        else:
            sep = ' ' if q.endswith(('?', '？', ':', '：')) else '：'
            out.append('- %s%s%s' % (q, sep, a_str))
    return '\n'.join(out)


def clean_prompt(s):
    """剥离 Codex 混入用户消息的系统上下文块、@文件引导头与图片封套标签，并将结构化问答回复转为可读文本。"""
    if not s:
        return ''
    if '<' not in s and '# Files mentioned by the user:' not in s and '# AGENTS.md instructions for ' not in s:
        return s.strip()
    if '<send_user_message_question_reply>' in s:
        s = QUESTION_REPLY_RE.sub(_format_question_reply, s)
    if '<' in s:
        s = INJECTED_INLINE.sub('\n', s)
        s = IMAGE_LINE_RE.sub('', s)
    if '# AGENTS.md instructions for ' in s:
        s = AGENTS_BLK.sub('', s)
    if '# Files mentioned by the user:' in s:
        s = FILES_MENTIONED_RE.sub('\n', s)
        if FILES_ONLY_RE.fullmatch(s):
            return ''
    st = s.strip()
    if not st or APPROVED_PREFIX.match(st):
        return ''
    return st


def injected(text):
    if not text:
        return False
    s = text.lstrip()
    if s.startswith('#'):
        return bool(AGENTS.match(s) or FILES_ONLY_RE.fullmatch(s))
    if s.startswith('Approved command prefix saved:'):
        return True
    if not s.startswith('<'):
        return False
    return bool(INJECTED.fullmatch(s) or IMAGE_TAG.fullmatch(s))


def data_image(url):
    """data:image/png;base64,… → Claude 形状的图片块。网址、本地路径不认。"""
    m = re.match(r'data:(image/[\w.+-]+);base64,', url if isinstance(url, str) else '')
    return {'type': 'image', 'source': {'type': 'base64', 'media_type': m.group(1), 'data': url[m.end():]}} if m else None


def item(c):
    """消息或工具输出里的一项 → Claude 形状的块，下标不变。"""
    if not isinstance(c, dict):
        return {'type': '?'}
    t = c.get('type')
    if t in ('input_text', 'output_text', 'text'):
        return {'type': 'text', 'text': c.get('text') or ''}
    if t in ('input_image', 'image'):
        return data_image(c.get('image_url')) or {'type': 'text', 'text': ''}
    return {'type': t or '?'}


def call(p):
    """工具调用 → (名字, 输入)。"""
    t = p.get('type')
    if t == 'function_call':
        raw = p.get('arguments')
        try:
            inp = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            inp = raw
        return p.get('name') or 'function', inp if isinstance(inp, dict) else {'arguments': inp}
    if t == 'custom_tool_call':
        return p.get('name') or 'tool', {'input': p.get('input') if isinstance(p.get('input'), str) else json.dumps(p.get('input'))}
    if t == 'local_shell_call':
        a = p.get('action') or {}
        return 'shell', {'command': a.get('command'), 'workdir': a.get('working_directory')}
    if t == 'web_search_call':
        a = p.get('action') or {}
        inp = {'query': a.get('query') or ' '.join(a.get('queries') or []) or a.get('url') or ''}
        if a.get('url'):
            inp['url'] = a['url']
        return 'web_search', inp
    return t, {k: v for k, v in p.items() if k not in ('type', 'id', 'status', 'call_id', 'encrypted_content')}


def output(p):
    """工具输出 → (Claude 形状的 content：文字或块列表, 是否失败)。
    老版本 shell 的输出是一段 JSON：{"output": …, "metadata": {"exit_code": …}}。"""
    out = p.get('output')
    if isinstance(out, str):
        try:
            j = json.loads(out) if out[:1] == '{' else None
        except ValueError:
            j = None
        if isinstance(j, dict) and isinstance(j.get('output'), str):
            return j['output'], (j.get('metadata') or {}).get('exit_code') not in (0, None)
        return out, False
    if isinstance(out, list):
        return [item(c) for c in out], False
    if isinstance(out, dict):
        body = out.get('content', out.get('output'))
        return (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)), out.get('success') is False
    return '', False


def shell_line(cmd):
    """['bash', '-lc', 'ls -la'] → 'ls -la'。"""
    if isinstance(cmd, list):
        if len(cmd) >= 3 and cmd[-2] in SHELL_FLAGS:
            return str(cmd[-1])
        return ' '.join(str(x) for x in cmd)
    return str(cmd or '')


def _first_meaningful(code):
    """取 JS/脚本的第一行有效代码（跳过空行与纯注释行）。"""
    for ln in code.splitlines():
        s = ln.strip()
        if s and not s.startswith('//') and not s.startswith('/*') and not s.startswith('*'):
            return s[:120]
    return code.strip().split('\n')[0][:120]


def describe(name, inp):
    """工具调用 → (显示的名字, 一行提示, 改到的文件)。"""
    code = inp.get('input') if isinstance(inp.get('input'), str) else ''
    first = compact_line
    if name == 'apply_patch':
        paths = list(dict.fromkeys(p.strip() for p in PATCH_FILE_RAW.findall(code)))
        return name, paths[0] if paths else first(code), paths
    if name == 'exec' and code:
        paths = list(dict.fromkeys(p.strip().replace('\\\\', '\\') for p in PATCH_FILE_JS.findall(code)))
        if paths:
            return 'apply_patch', paths[0], paths
        m = JS_CMD.search(code)
        if m:
            raw_cmd = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))
            if m.group(1) is not None:
                try:
                    cmd = json.loads('"%s"' % raw_cmd)
                except ValueError:
                    cmd = raw_cmd
            else:
                cmd = raw_cmd
            return 'exec_command', first(cmd), []
        tools = JS_TOOL.findall(code)
        if tools:
            return tools[0], _first_meaningful(code), []
        return name, _first_meaningful(code), []
    if name == 'js':
        js_code = inp.get('code') if isinstance(inp.get('code'), str) else code
        paths = list(dict.fromkeys(p.strip().replace('\\\\', '\\') for p in PATCH_FILE_JS.findall(js_code))) if js_code else []
        title = str(inp.get('title') or '').strip()
        hint = first(title) if title else (_first_meaningful(js_code) if js_code else '')
        return ('apply_patch' if paths else name), (paths[0] if paths and not title else hint), paths
    if name in ('shell', 'shell_command', 'local_shell', 'container.exec'):
        return name, first(shell_line(inp.get('command'))), []
    if name == 'wait':
        bits = [b for b in (('cell ' + str(inp['cell_id'])) if inp.get('cell_id') is not None else '',
                            _fmt_ms(inp.get('yield_time_ms'))) if b]
        return name, ' · '.join(bits), []
    if name == 'sleep':
        return name, _fmt_ms(inp.get('duration_ms')), []
    if name == 'send_message_to_user_async' and inp.get('message'):
        return name, first(inp['message']), []
    if name == 'request_user_input_async' and isinstance(inp.get('questions'), list):
        qs = [q.get('question') or q.get('header') for q in inp['questions'] if isinstance(q, dict)]
        pick = next((q for q in qs if isinstance(q, str) and q.strip()), '')
        return name, first(pick or ('%d 个问题' % len(inp['questions']))), []
    if name == 'write_stdin':
        bits = [b for b in (('#' + str(inp['session_id'])) if inp.get('session_id') is not None else '',
                            first(inp.get('chars')) if inp.get('chars') else '') if b]
        return name, ' '.join(bits)[:120], []
    if name == 'update_plan' and isinstance(inp.get('plan'), list):
        doing = [s.get('step') for s in inp['plan'] if isinstance(s, dict) and s.get('status') == 'in_progress']
        return name, first(doing[0] if doing else '%d 步' % len(inp['plan'])), []
    if name == 'spawn_agent':
        tn = str(inp.get('task_name') or inp.get('role') or '').strip()
        msg = str(inp.get('message') or inp.get('prompt') or '').strip()
        if is_opaque_cipher(msg):
            msg = ''
        if tn or msg:
            return name, first((tn + ': ' + msg) if tn and msg else (tn or msg)), []
        return name, '', []
    if name in ('send_message', 'followup_task'):
        to = str(inp.get('target') or inp.get('id') or '').strip()
        msg = str(inp.get('message') or '').strip()
        if is_opaque_cipher(msg):
            msg = ''
        if to or msg:
            return name, first((to + ': ' + msg) if to and msg else (to or msg)), []
        return name, '', []
    if name in ('wait_agent', 'close_agent'):
        to = inp.get('target') or inp.get('id') or inp.get('ids')
        if isinstance(to, list):
            to = ', '.join(str(x) for x in to[:4] if x)
        bits = [b for b in (first(to) if to else '', _fmt_ms(inp.get('timeout_ms')) if name == 'wait_agent' else '') if b]
        if bits:
            return name, ' · '.join(bits), []
    if name == 'list_agents':
        return name, first(inp.get('path_prefix') or '全部子代理'), []
    if name == 'list_agent_models':
        return name, '可用模型列表', []
    return name, tool_hint(inp), []


def content(d):
    """一行记录 → Claude 形状的 content 列表（下标和原记录一一对应），按需取工具详情和图片时用。"""
    p = d.get('payload') if d.get('type') == 'response_item' else None
    if not isinstance(p, dict):
        return None
    t = p.get('type')
    if t in ('message', 'agent_message'):
        return [item(c) for c in p.get('content') or []]
    if t in CALLS:
        name, inp = call(p)
        return [{'type': 'tool_use', 'id': p.get('call_id') or p.get('id'), 'name': name, 'input': inp}]
    if t in OUTPUTS:
        body, error = output(p)
        return [{'type': 'tool_result', 'tool_use_id': p.get('call_id'), 'content': body, 'is_error': error}]
    return None


def _build_usage(u, mid, model, ctx):
    n = lambda x: int(x) if isinstance(x, (int, float)) else 0
    inp, cr, cw = n(u.get('input_tokens')), n(u.get('cached_input_tokens')), n(u.get('cache_write_input_tokens'))
    out = n(u.get('output_tokens'))
    if not (inp or out or cr or cw):
        return None
    return {'mid': mid, 'model': model or ctx.get('model') or '',
            'effort': ctx.get('effort') or '', 'speed': ctx.get('speed') or '', 'inp': max(0, inp - cr - cw),
            'out': out, 'cr': cr, 'cw5': cw, 'cw1h': 0, 'web': 0,
            'think': n(u.get('reasoning_output_tokens'))}


def token_usage(p, ctx):
    """token_count 事件 → 一次回复的用量。OpenAI 的输入数里含了读、写缓存的部分，这里拆开；输出数里含推理。
    同一次回复的事件可能记两遍：编号用会话（或当前分页段）至今的累计总数，重复的自然合并。"""
    info = p.get('info') or {}
    last, total = info.get('last_token_usage') or {}, info.get('total_token_usage') or {}
    tot = int(total.get('total_tokens')) if isinstance(total.get('total_tokens'), (int, float)) else 0
    if not last or not tot:
        return None
    return _build_usage(last, 'codex:%s:%d' % (ctx.get('seg') or ctx.get('sid') or '', tot), '', ctx)


def usage_record(p, ctx):
    """Codex 0.177+ token_usage_record → 单次 API 调用的精确用量（含 response_id、model 与上下文压缩调用）。"""
    u = p.get('usage')
    if not isinstance(u, dict):
        return None
    rid = p.get('response_id')
    tot = (p.get('thread_token_usage') or {}).get('total_tokens')
    scope = ctx.get('seg') or ctx.get('sid') or ''
    mid = ('codex:resp:' + rid) if isinstance(rid, str) and rid else (
        'codex:%s:%d' % (scope, int(tot) if isinstance(tot, (int, float)) else 0))
    model = p.get('model') if isinstance(p.get('model'), str) and p['model'] else ''
    return _build_usage(u, mid, model, ctx)


def rate_limit(p, ctx, ts):
    """从 token_count.rate_limits 提取 5 小时 / 7 天窗口用量、套餐、重置时间与额度快照，同一文件每 5 分钟最多记一条。"""
    rl = p.get('rate_limits')
    if not isinstance(rl, dict) or not ts:
        return None
    fh = sd = fh_reset = sd_reset = None
    for slot in (rl.get('primary'), rl.get('secondary')):
        if not isinstance(slot, dict) or not isinstance(slot.get('used_percent'), (int, float)):
            continue
        mins = slot.get('window_minutes')
        if not isinstance(mins, (int, float)) or mins <= 0:
            continue
        val = round(float(slot['used_percent']), 1)
        rst = slot.get('resets_at')
        rst_ms = int(rst * 1000) if isinstance(rst, (int, float)) and rst > 0 else None
        if mins <= 360:
            fh, fh_reset = val, rst_ms
        else:
            sd, sd_reset = val, rst_ms
    if fh is None and sd is None:
        return None
    extra = {}
    if isinstance(rl.get('plan_type'), str) and rl['plan_type'].strip():
        extra['plan'] = rl['plan_type'].strip()
    if fh_reset:
        extra['fh_reset'] = fh_reset
    if sd_reset:
        extra['sd_reset'] = sd_reset
    cr = rl.get('credits')
    if isinstance(cr, dict):
        if cr.get('unlimited'):
            extra['credits_unlimited'] = True
        elif cr.get('has_credits') and cr.get('balance') is not None:
            try:
                bal = float(cr['balance'])
                if bal > 0:
                    extra['credits'] = round(bal, 2)
            except (TypeError, ValueError):
                pass
    # 按 5 分钟时间桶节流（ISO 前 16 位精确到分钟，按 5 分钟步进）
    bucket = ts[:15] + str(int(ts[15]) // 5) if len(ts) >= 16 and ts[15].isdigit() else ts[:16]
    cur_q = [bucket, fh, sd, extra.get('plan'), extra.get('credits')]
    if ctx.get('_q_b') == cur_q:
        return None
    ctx['_q_b'] = cur_q
    return {'ts': ts, 'acct': ctx.get('acct') or '', 'fh': fh, 'sd': sd, 'extra': extra or None}


def parse_line(d, ctx, extra=None):
    """一行 → ([(kind, data, text, tool)], 用量或 None)。ctx 是这个文件的上下文（线程 ID、目录、当前的模型……），
    跨行、跨次增量读取都保留着。"""
    t, p = d.get('type'), d.get('payload')
    if t == 'thread_name':
        name = (p.get('thread_name') if isinstance(p, dict) else None) or d.get('thread_name')
        if isinstance(name, str):
            ctx['title'] = name.strip()
        return [], None
    if not isinstance(p, dict):
        return [], None
    if t == 'session_meta':
        git = p.get('git') if isinstance(p.get('git'), dict) else {}
        src_val = p.get('source')
        if isinstance(src_val, dict):
            ts = (src_val.get('subagent') or {}).get('thread_spawn') if isinstance(src_val.get('subagent'), dict) else None
            if isinstance(ts, dict):
                if isinstance(ts.get('parent_thread_id'), str) and ts['parent_thread_id']:
                    ctx.setdefault('parent', ts['parent_thread_id'])
                apath = str(ts.get('agent_path') or '').strip()
                role = str(ts.get('agent_role') or '').strip()
                nick = str(ts.get('agent_nickname') or '').strip()
                if apath:
                    ctx.setdefault('agent_path', apath)
                if role:
                    ctx.setdefault('agent_role', role)
                if nick:
                    ctx.setdefault('agent_nick', nick)
                lbl = agent_label(apath, nick, role)
                if lbl:
                    ctx.setdefault('agent_name', lbl)
            src_val = 'subagent'
        for k, v in (('sid', p.get('id')), ('cwd', p.get('cwd')), ('version', p.get('cli_version')), ('origin', p.get('originator')),
                     ('source', src_val), ('acct', p.get('creator_account_id')), ('provider', p.get('model_provider')),
                     ('branch', git.get('branch')), ('forked_from', p.get('forked_from_id')),
                     ('history_mode', p.get('history_mode')), ('meta_ts', p.get('timestamp') or d.get('timestamp'))):
            if isinstance(v, str) and v:
                ctx.setdefault(k, v)            # 只认第一份：分叉出来的记录会带上原线程的 session_meta
        hb = p.get('history_base')
        if isinstance(hb, dict) and 'history_base' not in ctx:
            hb_clean = {}
            if isinstance(hb.get('thread_id'), str) and hb['thread_id'].strip():
                hb_clean['thread_id'] = hb['thread_id'].strip()
            for hk in ('end_ordinal_exclusive', 'end_byte_offset'):
                hv = hb.get(hk)
                if isinstance(hv, int) and not isinstance(hv, bool) and hv >= 0:
                    hb_clean[hk] = hv
            if hb_clean:
                ctx['history_base'] = hb_clean
        return [], None
    if t == 'turn_context':
        mode = (p.get('collaboration_mode') or {}).get('settings') or {}
        ctx['model'] = p.get('model') or mode.get('model') or ctx.get('model') or ''
        ctx['effort'] = p.get('effort') or mode.get('reasoning_effort') or ctx.get('effort') or ''
        tier = p.get('service_tier') if 'service_tier' in p else mode.get('service_tier')
        if tier is not None:
            ctx['speed'] = 'fast' if tier in ('fast', 'priority') else ''
        ap = clean_approval(p.get('approval_policy'))
        if ap:
            ctx['approval'] = ap
        if isinstance(p.get('cwd'), str) and p['cwd']:
            ctx.setdefault('cwd', p['cwd'])
        return [], None
    if t == 'compacted':
        msg = p.get('message') if isinstance(p.get('message'), str) else ''
        recs = [('compact', {'trigger': None, 'pre': None, 'post': None}, '', '')]
        if msg.strip():
            recs.append(('user', {'b': [['text', msg]], 'compact': 1}, '', ''))
        return recs, None
    if t == 'token_usage_record':
        ctx['has_tur'] = 1
        return [], usage_record(p, ctx)
    if t == 'event_msg':
        et = p.get('type')
        if et == 'token_count':
            q = rate_limit(p, ctx, d.get('timestamp') or '')
            if q:
                ctx['_quota'] = q
            return [], None if ctx.get('has_tur') else token_usage(p, ctx)
        if et == 'thread_settings_applied':
            ts = p.get('thread_settings')
            if isinstance(ts, dict):
                if isinstance(ts.get('model'), str) and ts['model']:
                    ctx['model'] = ts['model']
                if isinstance(ts.get('reasoning_effort'), str) and ts['reasoning_effort']:
                    ctx['effort'] = ts['reasoning_effort']
                if 'service_tier' in ts and ts['service_tier'] is not None:
                    ctx['speed'] = 'fast' if ts['service_tier'] in ('fast', 'priority') else ''
                ap = clean_approval(ts.get('approval_policy'))
                if ap:
                    ctx['approval'] = ap
                if isinstance(ts.get('cwd'), str) and ts['cwd']:
                    ctx.setdefault('cwd', ts['cwd'])
            return [], None
        if et == 'turn_aborted':
            return [('user', {'b': [['text', '[Request interrupted by user]']]}, '', '')], None
        return [], None
    if t != 'response_item':
        return [], None
    pt, model = p.get('type'), ctx.get('model') or ''
    if pt == 'message' and p.get('role') in ('user', 'assistant'):
        role, blocks, texts = p['role'], [], []
        for i, c in enumerate(p.get('content') or []):
            if not isinstance(c, dict):
                continue
            if c.get('type') in ('input_text', 'output_text', 'text'):
                s = c.get('text') or ''
                if s.strip() and not (role == 'user' and injected(s)):
                    blocks.append(['text', s])
                    texts.append(s)
            elif c.get('type') == 'input_image' and data_image(c.get('image_url')):
                blocks.append(['img', i])
        if not blocks:
            return [], None
        return [(role, {'b': blocks} if role == 'user' else {'b': blocks, 'model': model}, '\n'.join(texts), '')], None
    if pt == 'agent_message':
        raw_c = p.get('content')
        has_enc = False
        if isinstance(raw_c, str):
            texts = [raw_c] if raw_c.strip() else []
        else:
            texts = []
            for c in (raw_c or ()):
                if not isinstance(c, dict):
                    continue
                ct = c.get('type')
                if ct == 'encrypted_content' or c.get('encrypted_content'):
                    has_enc = True
                elif ct in ('input_text', 'output_text', 'text') and (c.get('text') or '').strip():
                    texts.append(c.get('text'))
        if not texts and not has_enc:
            return [], None
        author, recipient = str(p.get('author') or '').strip(), str(p.get('recipient') or '').strip()
        route = ('%s → %s' % (author, recipient)) if author and recipient else (author or recipient)
        joined = '\n\n'.join(texts)
        msg_type = ''
        payload_text = joined
        m_env = AGENT_ENV_RE.match(joined)
        if m_env:
            msg_type = m_env.group(1).strip().upper()
            payload_text = joined[m_env.end():]
        pmsg = trim_peer_text(payload_text, 1200)
        is_cipher = not pmsg and (has_enc or bool(m_env))
        if not pmsg and not is_cipher:
            return [], None
        if is_cipher:
            enc_note = '（Codex 已加密该条正文，本地仅保留路由与时间）'
            body = ('[%s]%s' % (route, enc_note)) if route else enc_note
        else:
            clean_full = payload_text.strip()
            body = ('[%s]\n%s' % (route, clean_full)) if route else clean_full
        self_path = (ctx.get('agent_path') or '/root').strip()
        ags = ['path:' + ep for ep in dict.fromkeys((author, recipient)) if ep and ep != '/root' and ep != self_path]
        rec = {'b': [['text', body]], 'origin': 'peer'}
        if author:
            rec['peer_from'] = author
        if recipient:
            rec['peer_to'] = recipient
        if msg_type:
            rec['msg_type'] = msg_type
        if is_cipher:
            rec['cipher'] = 1
        elif pmsg:
            rec['peer_msg'] = pmsg
        if ags:
            rec['agents'] = ags
        return [('user', rec, '', '')], None
    if pt == 'reasoning':
        texts = [s.get('text') for s in p.get('summary') or [] if isinstance(s, dict) and s.get('text')]
        texts += [s.get('text') for s in p.get('content') or [] if isinstance(s, dict) and s.get('text')]
        return ([('assistant', {'b': [['think', '\n\n'.join(texts)]], 'model': model}, '', '')] if texts else []), None
    if pt in CALLS:
        name, inp = call(p)
        shown, hint, paths = describe(name, inp)
        cid = p.get('call_id') or p.get('id')
        code = inp.get('input') if isinstance(inp.get('input'), str) else (inp.get('code') if isinstance(inp.get('code'), str) else '')
        extra_blk = {}
        if paths:
            extra_blk['paths'] = paths
        if cid and (shown == 'spawn_agent' or (name in ('exec', 'js') and JS_SPAWN.search(code))):
            extra_blk['rel'] = 'spawn'
            extra_blk['msg_type'] = 'NEW_TASK'
            sp = ctx.setdefault('_spawns', [])
            sp.append(cid)
            if len(sp) > 32:
                del sp[:-32]
            tn = inp.get('task_name')
            if isinstance(tn, str) and tn.strip():
                extra_blk['agent_ref'] = 'path:' + tn.strip()
            raw_m = inp.get('message') or inp.get('prompt') or ''
            pmsg = trim_peer_text(raw_m, 1200)
            if pmsg:
                extra_blk['peer_msg'] = pmsg
            elif is_opaque_cipher(raw_m):
                extra_blk['cipher'] = 1
        elif shown in ('send_message', 'followup_task'):
            extra_blk['rel'] = 'peer'
            extra_blk['msg_type'] = 'NEW_TASK' if shown == 'followup_task' else 'MESSAGE'
            to = inp.get('target') or inp.get('id')
            if isinstance(to, str) and to.strip():
                s_to = to.strip()
                extra_blk['peer_to'] = s_to
                if s_to != '/root':
                    extra_blk['agent_ref'] = s_to.lower() if UUID_RE.fullmatch(s_to) else ('path:' + s_to)
            raw_m = inp.get('message') or ''
            pmsg = trim_peer_text(raw_m, 1200)
            if pmsg:
                extra_blk['peer_msg'] = pmsg
            elif is_opaque_cipher(raw_m):
                extra_blk['cipher'] = 1
        elif shown in ('wait_agent', 'close_agent'):
            extra_blk['rel'] = 'ctrl'
            to = inp.get('target') or inp.get('id')
            if isinstance(to, str) and to.strip() and to.strip() != '/root':
                s_to = to.strip()
                extra_blk['agent_ref'] = s_to.lower() if UUID_RE.fullmatch(s_to) else ('path:' + s_to)
            elif isinstance(inp.get('ids'), list):
                refs = [(s.lower() if UUID_RE.fullmatch(s) else ('path:' + s))
                        for x in inp['ids'] if isinstance(x, str) and (s := x.strip()) and s != '/root']
                if refs:
                    extra_blk['agent_refs'] = list(dict.fromkeys(refs))
        if shown == 'update_plan' and isinstance(inp.get('plan'), list):
            p_items = [[compact_line(x.get('step') or x.get('title') or '', 160), norm_plan_status(x.get('status'))]
                       for x in inp['plan'] if isinstance(x, dict) and (x.get('step') or x.get('title'))]
            if p_items:
                extra_blk['plan'] = {'op': 'set', 'items': p_items}
        elif shown == 'web_search':
            u = str(inp.get('url') or '').strip()[:500]
            q = compact_line(inp.get('query') or '', 160)
            dom = url_domain(u)
            if u and (not q or q == u):
                extra_blk['web'] = {'kind': 'fetch', 'title': dom or u[:80], 'url': u, 'domain': dom}
            elif q:
                extra_blk['web'] = {'kind': 'search', 'title': q, 'url': u, 'domain': dom}
        blk = ['use', cid, shown, hint, 0, extra_blk or None]
        return [('assistant', {'b': [blk], 'model': model}, '',
                 '%s %s %s' % (shown, hint, tool_search_text(inp)))], None
    if pt in OUTPUTS:
        body, error = output(p)
        if isinstance(body, list):
            text = '\n'.join(c.get('text') or '' for c in body if c.get('type') == 'text')
            images = [j for j, c in enumerate(body) if c.get('type') == 'image']
        else:
            text, images = body, []
        cid = p.get('call_id')
        agent, agents = None, None
        sp = ctx.get('_spawns')
        if sp and cid in sp:
            sp.remove(cid)
            uuids = list(dict.fromkeys(m.lower() for m in UUID_RE.findall(text)))
            if uuids:
                agent = uuids[0]
                if len(uuids) > 1:
                    agents = uuids
            elif text.lstrip().startswith('{'):
                try:
                    rj = json.loads(text)
                except ValueError:
                    rj = None
                if isinstance(rj, dict):
                    tn = rj.get('task_name') or rj.get('agent_path')
                    if isinstance(tn, str) and tn.strip():
                        agent = 'path:' + tn.strip()
        res_blk = ['res', cid, 0, '', len(text), images, error, [], agent]
        if agents:
            res_blk.append(agents)
        rec_data = {'b': [res_blk], 'has_ag': 1} if agent else {'b': [res_blk]}
        return [('user', rec_data, '', '' if is_opaque_cipher(text) else text[:1000])], None
    return [], None


def finalize_meta(ctx, meta, last_ts):
    ctx.pop('_quota', None)
    ctx['ts'] = last_ts
    meta['cwd'] = ctx.get('cwd') or meta['cwd']
    meta['title'] = ctx.get('title') or None
