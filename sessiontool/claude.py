"""Claude Code / 桌面应用的会话记录：~/.claude/projects/<项目>/<会话>.jsonl（及子代理 subagents/*.jsonl）。

与 codex.py、gemini.py 保持统一的适配器形态：
- file_cli(path)：从路径提取会话/子代理编号；
- parse_record / usage / parse_line：解析消息块、附件队列、系统事件、文件元信息与 token 用量；
- content(d)：按需取工具详情与图片时返回原始 content 列表。
"""
import json
import os
import re

from .util import (
    compact_line, flatten_result, is_base64_image, norm_plan_status,
    tool_hint, tool_search_text, trim_peer_text, url_domain,
)

TS_KEY = 'timestamp'
_SKIP_BLOB_TYPES = (
    b'"api-request-blob"', b'"api-request-shape"', b'"api-request"',
    b'"file-history-snapshot"', b'"prompt_snapshot"', b'"hook_success"',
    b'"skill_listing"', b'"last-prompt"', b'"queue-operation"',
)


def skip_line_bytes(line):
    """安全字节预跳过：仅跳过完全不含 uuid 且无元信息副作用的巨型请求快照行，100% 保持 parentUuid 回退分叉链完整。"""
    if len(line) <= 512 or b'"uuid"' in line:
        return False
    head, tail = line[:180], line[-180:]
    return any(tok in head or tok in tail for tok in _SKIP_BLOB_TYPES)
LOCAL_IMAGE = re.compile(r'\[Image: source: ([^\]\r\n]+\.(?:png|jpe?g|gif|webp))\]', re.I)
EMAIL = re.compile(r'([\w.+-]+@[\w-]+(?:\.[\w-]+)+)')
EDIT_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
PASTED_RE = re.compile(r'<pasted_content\b[^>]*>(.*?)</pasted_content(?:\s[^>]*)?>', re.S)
SYS_TAG_RE = re.compile(r'<(system-reminder|ide_opened_file|ide_selection)>.*?</\1>', re.S)
CMD_OUT_RE = re.compile(r'<(local-command|bash)-(stdout|stderr|caveat)>.*?</\1-\2>', re.S)
IMG_SRC_RE = re.compile(r'\[Image: source: [^\]\n]+\]')
CMD_ENV_RE = re.compile(r'\s*(?:<(command-(?:message|name|args))>.*?</\1>\s*)+', re.S)
CMD_NAME_RE = re.compile(r'<command-name>(.*?)</command-name>', re.S)
CMD_ARGS_RE = re.compile(r'<command-args>(.*?)</command-args>', re.S)
BASH_ENV_RE = re.compile(r'\s*<bash-input>(.*?)</bash-input>\s*', re.S)


def clean_prompt(s):
    """去掉 Claude 应用/CLI 塞进用户消息里的机器标签，只留用户实际输入的文字。
    仅当整条消息（剥离系统附着标签后）确实是斜杠命令或 ! 命令封套时才折叠，避免误吞正文中讨论标签的长提问。"""
    if not s or ('<' not in s and '[Image: source:' not in s):
        return s.strip() if s else ''
    s = PASTED_RE.sub(r'\1', s)
    s = SYS_TAG_RE.sub('', s)
    s = CMD_OUT_RE.sub('', s)
    s = IMG_SRC_RE.sub('', s)
    st = s.strip()
    if st.startswith('<command-') and CMD_ENV_RE.fullmatch(st):
        m = CMD_NAME_RE.search(st)
        if m:
            cmd = m.group(1).strip()
            if cmd and not cmd.startswith('/'):
                cmd = '/' + cmd
            args = CMD_ARGS_RE.search(st)
            return (cmd + ' ' + (args.group(1).strip() if args else '')).strip()
    if st.startswith('<bash-input>'):
        b = BASH_ENV_RE.fullmatch(st)
        if b:
            cmd = b.group(1).strip()
            return ('! ' + cmd) if cmd else ''
    return st


def file_cli(path):
    return os.path.splitext(os.path.basename(path))[0]


def is_agent_file(path):
    """子代理的记录放在 <会话>/subagents/ 下，一个子代理一个文件。"""
    return os.path.basename(os.path.dirname(path)) == 'subagents'


def prompt_blocks(prompt):
    """回复进行中追加的消息（attachment.prompt）→ (块列表, 文字)。带的图片按下标登记。"""
    if isinstance(prompt, str):
        return ([['text', prompt]], prompt) if prompt.strip() else ([], '')
    blocks, texts = [], []
    for i, b in enumerate(prompt if isinstance(prompt, list) else []):
        if not isinstance(b, dict):
            continue
        if b.get('type') == 'text' and (b.get('text') or '').strip():
            texts.append(b['text'])
        elif b.get('type') == 'image' and is_base64_image(b):
            blocks.append(['img', i])
    text = '\n'.join(texts)
    return ([['text', text]] if text else []) + blocks, text


def _coerce_plan_val(val):
    """兼容 MCP 参数把数组/数字/布尔序列化成 JSON 字符串的情况（如 done='[1, 2]'、start='3'）。"""
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('[') and s.endswith(']')) or s.isdigit() or s.lower() in ('true', 'false'):
            try:
                return json.loads(s)
            except ValueError:
                pass
        if s.lower() == 'true':
            return True
        if s.lower() == 'false':
            return False
    return val


def describe_tool(name, inp):
    """为 Claude Code / 桌面应用的常见与新版内置工具提取一行可读提示。"""
    if not isinstance(inp, dict):
        return tool_hint(inp)
    first = compact_line
    if name in ('mcp__ccd_turn__update_plan', 'update_plan'):
        sc = inp.get('scope')
        if isinstance(sc, str) and sc.strip():
            return first(sc)
        items = _coerce_plan_val(inp.get('items'))
        if isinstance(items, list) and items:
            item_lbl = lambda x: (x.get('content') or x.get('title') or x.get('step') or x.get('label') or x.get('text'))
            doing = [item_lbl(x) for x in items
                     if isinstance(x, dict) and x.get('status') in ('in_progress', 'active')]
            pick = next((x for x in doing if isinstance(x, str) and x.strip()), None)
            if pick:
                return first(pick)
            first_item = items[0]
            if isinstance(first_item, str) and first_item.strip():
                return first(first_item)
            if isinstance(first_item, dict):
                lbl = item_lbl(first_item)
                if isinstance(lbl, str) and lbl.strip():
                    return first(lbl)
            return '%d 步' % len(items)

        def fmt_ref(val):
            if isinstance(val, int) and not isinstance(val, bool):
                return '#%d' % val
            if isinstance(val, str) and val.strip():
                s = val.strip()
                return ('#%s' % s) if s.isdigit() else first(s)
            if isinstance(val, list):
                return ', '.join(r for x in val if (r := fmt_ref(x)))
            return ''

        step_bits = []
        done_ref = fmt_ref(_coerce_plan_val(inp.get('done')))
        if done_ref:
            step_bits.append('完成 ' + done_ref)
        raw_st = _coerce_plan_val(inp.get('start'))
        if isinstance(raw_st, int) and not isinstance(raw_st, bool):
            step_bits.append('开始 #%d' % raw_st)
        elif isinstance(raw_st, str) and raw_st.strip():
            step_bits.append(('开始 ' + first(raw_st)) if step_bits else first(raw_st))
        raw_adv = _coerce_plan_val(inp.get('advance'))
        if raw_adv is True:
            step_bits.append('推进下一步')
        elif isinstance(raw_adv, str) and raw_adv.strip():
            step_bits.append('推进 ' + first(raw_adv))
        if step_bits:
            return first(' · '.join(step_bits))
    if name == 'mcp__ccd_turn__wrap_up':
        for k in ('recap', 'ask', 'blocked'):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return first(v)
    if name == 'AskUserQuestion' and isinstance(inp.get('questions'), list):
        qs = [q.get('question') for q in inp['questions'] if isinstance(q, dict) and q.get('question')]
        if qs:
            return first(qs[0])
    if name == 'SendMessage':
        to = str(inp.get('to') or inp.get('recipient') or '').strip()
        body = str(inp.get('summary') or inp.get('message') or inp.get('content') or '').strip()
        if to and body:
            return first(to + ': ' + body)
        if body or to:
            return first(body or to)
    if name == 'TaskStop' and inp.get('task_id'):
        return first(inp['task_id'])
    if name == 'TaskUpdate':
        bits = [b for b in (('#' + str(inp['taskId'])) if inp.get('taskId') is not None else '',
                            str(inp.get('status') or '').strip(),
                            str(inp.get('subject') or inp.get('activeForm') or '').strip()) if b]
        if bits:
            return first(' '.join(bits))
    if name in ('Mark chapter', 'mcp__ccd_session__mark_chapter'):
        for k in ('title', 'summary'):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return first(v)
    if name == 'mcp__ccd_session__start_session':
        for k in ('title', 'name', 'prompt'):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return first(v)
    if name == 'mcp__ccd_session_mgmt__get_usage' and not inp:
        return '查看会话用量'
    if name == 'SubagentHandback':
        for k in ('message', 'summary'):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return first(v)
    if name == 'ScheduleWakeup':
        if inp.get('stop'):
            return '停止'
        delay = ('%ss' % inp['delaySeconds']) if inp.get('delaySeconds') is not None else ''
        reason = str(inp.get('reason') or '').strip()
        if delay or reason:
            return first(' · '.join(b for b in (delay, reason) if b))
    if name == 'mcp__Claude_Browser__javascript_tool':
        act = str(inp.get('action') or '').strip()
        txt = next((ln.strip() for ln in str(inp.get('text') or '').splitlines() if ln.strip()), '')
        if act or txt:
            return first(': '.join(b for b in (act, txt) if b))
    if name in ('mcp__Claude_Browser__get_page_text', 'mcp__Claude_Browser__tabs_close', 'mcp__Claude_Browser__tabs_context'):
        bits = [b for b in (('tab ' + str(inp['tabId'])) if inp.get('tabId') is not None else '',
                            ('max ' + str(inp['max_chars'])) if inp.get('max_chars') is not None else '') if b]
        if bits:
            return first(' · '.join(bits))
    h = tool_hint(inp)
    if h:
        return h
    for k in ('title', 'subject', 'summary', 'message', 'reason', 'session_id', 'sessionId',
              'task_id', 'taskId', 'terminal_id', 'name', 'pmids', 'ids', 'citations', 'action', 'id'):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return first(v)
        if isinstance(v, list) and v:
            joined = ', '.join(str(x).strip() for x in v[:4] if x is not None and str(x).strip())
            if joined:
                return first(joined + (' …' if len(v) > 4 else ''))
    return ''


def parse_record(d, sidechain=False):
    """一行 JSON → (kind, data, text, tool)。只参与父子关系的行返回 ('link', None, '', '')。

    sidechain=True 用于子代理自己的记录文件：那里每一行都带 isSidechain。
    """
    link = ('link', None, '', '')
    t = d.get('type')
    if t in ('user', 'assistant'):
        if d.get('isSidechain') and not sidechain:
            return link
        msg = d.get('message') or {}
        content_val = msg.get('content')
        if isinstance(content_val, str):
            content_val = [{'type': 'text', 'text': content_val}]
        if not isinstance(content_val, list):
            return link
        blocks, texts, tools = [], [], []
        has_ag = False
        for i, b in enumerate(content_val):
            if not isinstance(b, dict):
                continue
            bt = b.get('type')
            if bt == 'text':
                s = b.get('text') or ''
                if s.strip():
                    blocks.append(['text', s])
                    texts.append(s)
            elif bt == 'image':
                if is_base64_image(b):
                    blocks.append(['img', i])
            elif bt == 'thinking':
                s = (b.get('thinking') or '').strip()
                if s:
                    blocks.append(['think', s])
            elif bt == 'tool_use':
                inp = b.get('input')
                name = b.get('name') or '?'
                hint = describe_tool(name, inp)
                extra_blk = {}
                if isinstance(inp, dict):
                    if name == 'SendUserFile':
                        # 发给你的文件：记下路径，页面上直接列出来，图片还能显示
                        files = [f for f in inp.get('files') or [] if isinstance(f, str)]
                        extra_blk['files'] = files
                        extra_blk['caption'] = str(inp.get('caption') or '')[:500]
                    elif name in ('Agent', 'Task'):
                        extra_blk['rel'] = 'spawn'
                        pmsg = trim_peer_text(inp.get('prompt') or inp.get('description') or '')
                        if pmsg:
                            extra_blk['peer_msg'] = pmsg
                    elif name in ('SendMessage', 'SubagentHandback'):
                        extra_blk['rel'] = 'peer'
                        to = str(inp.get('to') or inp.get('recipient') or '').strip()
                        if to:
                            extra_blk['peer_to'] = to
                            extra_blk['agent_ref'] = to if re.fullmatch(r'[0-9a-f-]{6,36}', to, re.I) else ('name:' + to)
                        pmsg = trim_peer_text(inp.get('message') or inp.get('content') or inp.get('summary') or '')
                        if pmsg:
                            extra_blk['peer_msg'] = pmsg
                    elif name in ('TaskOutput', 'TaskStop'):
                        extra_blk['rel'] = 'ctrl'
                    if name == 'TodoWrite' and isinstance(inp.get('todos'), list):
                        p_items = [[compact_line(x.get('content') or x.get('title') or x.get('activeForm') or '', 160),
                                    norm_plan_status(x.get('status'))]
                                   for x in inp['todos']
                                   if isinstance(x, dict) and (x.get('content') or x.get('title') or x.get('activeForm'))]
                        if p_items:
                            extra_blk['plan'] = {'op': 'set', 'items': p_items}
                    elif name in ('mcp__ccd_turn__update_plan', 'update_plan'):
                        raw_items = _coerce_plan_val(inp.get('items'))
                        p_items = []
                        if isinstance(raw_items, list) and raw_items:
                            for x in raw_items:
                                if isinstance(x, str) and x.strip():
                                    p_items.append([compact_line(x, 160), 'pending'])
                                elif isinstance(x, dict):
                                    lbl = compact_line(
                                        x.get('content') or x.get('title') or x.get('step') or x.get('label') or x.get('text') or '',
                                        160,
                                    )
                                    if lbl:
                                        p_items.append([lbl, norm_plan_status(x.get('status'))])
                        if p_items:
                            plan_obj = {'op': 'set', 'items': p_items}
                            sc = compact_line(inp.get('scope') or '', 80)
                            if sc:
                                plan_obj['title'] = sc
                            extra_blk['plan'] = plan_obj
                        else:
                            step_obj = {'op': 'step'}
                            raw_done = _coerce_plan_val(inp.get('done'))
                            if isinstance(raw_done, int) and not isinstance(raw_done, bool):
                                step_obj['done'] = [raw_done]
                            elif isinstance(raw_done, str) and raw_done.strip():
                                step_obj['done'] = [compact_line(raw_done, 160)]
                            elif isinstance(raw_done, list):
                                d_clean = []
                                for dv in raw_done:
                                    dv = _coerce_plan_val(dv)
                                    if isinstance(dv, int) and not isinstance(dv, bool):
                                        d_clean.append(dv)
                                    elif isinstance(dv, str) and dv.strip():
                                        d_clean.append(compact_line(dv, 160))
                                if d_clean:
                                    step_obj['done'] = d_clean
                            raw_start = _coerce_plan_val(inp.get('start'))
                            if isinstance(raw_start, int) and not isinstance(raw_start, bool):
                                step_obj['start'] = raw_start
                            elif isinstance(raw_start, str) and raw_start.strip():
                                step_obj['start'] = compact_line(raw_start, 160)
                            raw_adv = _coerce_plan_val(inp.get('advance'))
                            if raw_adv is True:
                                step_obj['advance'] = True
                            elif isinstance(raw_adv, str) and raw_adv.strip():
                                step_obj['advance'] = compact_line(raw_adv, 160)
                            if len(step_obj) > 1:
                                extra_blk['plan'] = step_obj
                    elif name == 'TaskCreate':
                        subj = compact_line(inp.get('subject') or inp.get('title') or inp.get('activeForm') or inp.get('description') or '', 160)
                        if subj:
                            extra_blk['plan'] = {'op': 'add', 'title': subj}
                    elif name == 'TaskUpdate':
                        tid = str(inp.get('taskId') if inp.get('taskId') is not None else (inp.get('id') or '')).strip()
                        raw_st = str(inp.get('status') or '').strip().lower()
                        subj = compact_line(inp.get('subject') or inp.get('title') or '', 160)
                        if tid or subj:
                            st_val = 'deleted' if raw_st in ('deleted', 'removed') else (norm_plan_status(raw_st) if raw_st else '')
                            extra_blk['plan'] = {'op': 'upd', 'id': tid, 'status': st_val, 'title': subj}
                    elif name == 'WebSearch':
                        q = compact_line(inp.get('query') or '', 160)
                        doms = ', '.join(str(x).strip() for x in (inp.get('allowed_domains') or ())[:2] if x)
                        if q:
                            extra_blk['web'] = {'kind': 'search', 'title': q, 'url': '', 'domain': doms}
                    elif name == 'WebFetch':
                        u = str(inp.get('url') or '').strip()[:500]
                        if u:
                            dom = url_domain(u)
                            extra_blk['web'] = {'kind': 'fetch', 'title': compact_line(inp.get('prompt') or '', 100) or dom or u[:80],
                                                'url': u, 'domain': dom}
                blocks.append(['use', b.get('id'), name, hint, i, extra_blk or None])
                tools.append('%s %s %s' % (name, hint, tool_search_text(inp)))
            elif bt == 'tool_result':
                text, images = flatten_result(b.get('content'))
                local = LOCAL_IMAGE.findall(text)[:20]
                result = d.get('toolUseResult')
                agent = result.get('agentId') if isinstance(result, dict) else None
                ag_str = agent if isinstance(agent, str) and agent else None
                if ag_str:
                    has_ag = True
                head80 = text[:80]
                res_pv = head80 if ('#' in head80 and 'task' in head80.lower()) else ''
                blocks.append(['res', b.get('tool_use_id'), i, res_pv, len(text), images,
                               bool(b.get('is_error')), local, ag_str])
                tools.append(text[:1000])
        if not blocks:
            return link
        data = {'b': blocks}
        if has_ag:
            data['has_ag'] = 1
        if d.get('isMeta'):
            data['meta'] = 1
        if d.get('isCompactSummary'):
            data['compact'] = 1
        if msg.get('model') == '<synthetic>' or d.get('isApiErrorMessage'):
            data['synthetic'] = 1
        elif t == 'assistant' and msg.get('id'):
            data['mid'] = msg['id']
            data['model'] = msg.get('model') or ''
        origin = (d.get('origin') or {}).get('kind')
        if origin:
            data['origin'] = origin
        return t, data, '\n'.join(texts), '\n'.join(tools)
    if t == 'attachment':
        # 回复进行中你追加的消息不记成 user 行，只在这里
        a = d.get('attachment') or {}
        if (a.get('type') == 'queued_command' and a.get('commandMode') == 'prompt'
                and (a.get('origin') or {}).get('kind') in (None, 'human')):
            blocks, text = prompt_blocks(a.get('prompt'))
            if blocks:
                return 'queued', {'b': blocks}, text, ''
        return link
    if t == 'system':
        sub = d.get('subtype')
        if sub == 'compact_boundary':
            m = d.get('compactMetadata') or {}
            return 'compact', {'trigger': m.get('trigger'), 'pre': m.get('preTokens'), 'post': m.get('postTokens')}, '', ''
        if sub == 'local_command':
            run = d.get('commandRun') or {}
            out = re.sub(r'</?local-command-\w+>', '', str(d.get('content') or '')).strip()
            return 'cmd', {'cmd': run.get('command'), 'args': run.get('args'), 'out': out[:20000]}, '', ''
    return link


def usage(d):
    """助手消息那一行上的用量。一次回复拆成多行时每行都带同一份，统计时按消息编号去重。"""
    msg = d.get('message') or {}
    if d.get('type') != 'assistant' or not msg.get('id') or msg.get('model') == '<synthetic>' or d.get('isApiErrorMessage'):
        return None
    u = msg.get('usage') or {}
    n = lambda x: int(x or 0) if isinstance(x, (int, float)) else 0
    inp, out = n(u.get('input_tokens')), n(u.get('output_tokens'))
    cr = n(u.get('cache_read_input_tokens'))
    cw = n(u.get('cache_creation_input_tokens'))
    web = n((u.get('server_tool_use') or {}).get('web_search_requests'))
    # 复刻或重启文件里复制的旧消息常带全零 usage，跳过以免在按 mid 去重时覆盖真实用量
    if not (inp or out or cr or cw or web):
        return None
    cw1h = min(cw, n((u.get('cache_creation') or {}).get('ephemeral_1h_input_tokens')))
    speed = u.get('speed') or ('fast' if u.get('service_tier') == 'priority' else '')
    return {'mid': msg['id'], 'model': msg.get('model') or '', 'effort': d.get('effort') or d.get('perTurnEffort') or '',
            'speed': speed, 'inp': inp, 'out': out,
            'cr': cr, 'cw5': cw - cw1h, 'cw1h': cw1h,
            'web': web,
            'think': n((u.get('output_tokens_details') or {}).get('thinking_tokens'))}


def content(d):
    """普通消息的内容在 message.content；回复进行中追加的消息在 attachment.prompt。"""
    return (d.get('message') or {}).get('content') or (d.get('attachment') or {}).get('prompt')


def update_meta(d, ctx, meta):
    """收集行上的文件级元信息（入口、版本、标题、目录、邮箱、组织、账号、权限与模型），就地更新 ctx 和 meta。"""
    t = d.get('type')
    for k in ('entrypoint', 'version'):
        if isinstance(d.get(k), str) and d[k]:
            ctx.setdefault(k, d[k])
    if d.get('sessionKind') in ('bg', 'daemon', 'daemon-worker'):
        ctx.setdefault('kind', d['sessionKind'])
    if isinstance(d.get('gitBranch'), str) and d['gitBranch']:
        ctx['branch'] = d['gitBranch']
    if t == 'agent-name' and 'agentName' in d:
        ctx['agent_name'] = str(d.get('agentName') or '').strip()
    elif t == 'custom-title' and 'customTitle' in d:
        ctx['custom_title'] = str(d.get('customTitle') or '').strip()
    elif t == 'ai-title' and 'aiTitle' in d:
        ctx['ai_title'] = str(d.get('aiTitle') or '').strip()
    elif t == 'summary' and 'summary' in d:
        ctx['summary'] = str(d.get('summary') or '').strip()
    elif t == 'history-suppression':
        ctx['suppressed'] = 1
    elif t == 'mode' and isinstance(d.get('mode'), str) and d['mode']:
        ctx['permission'] = d['mode']
    elif t == 'session-owner':
        if isinstance(d.get('accountUuid'), str) and d['accountUuid']:
            ctx['account'] = d['accountUuid']
        if isinstance(d.get('organizationUuid'), str) and d['organizationUuid']:
            meta['org'] = d['organizationUuid']
    elif t == 'relocated' and isinstance(d.get('relocatedCwd'), str) and d['relocatedCwd']:
        meta['cwd'] = d['relocatedCwd']
    elif t == 'assistant':
        msg = d.get('message') or {}
        m = msg.get('model')
        if isinstance(m, str) and m and m != '<synthetic>' and not d.get('isApiErrorMessage'):
            ctx['model'] = m
            eff = d.get('effort') or d.get('perTurnEffort')
            if isinstance(eff, str) and eff:
                ctx['effort'] = eff
    elif t == 'attachment':
        a = d.get('attachment') or {}
        if a.get('type') == 'session_context':
            m = EMAIL.search(str((a.get('context') or {}).get('userEmail') or ''))
            if m:
                meta['email'] = m.group(1)
        elif a.get('type') == 'credential_org' and a.get('organizationUuid'):
            meta['org'] = a['organizationUuid']
    if not meta.get('cwd') and d.get('cwd'):
        meta['cwd'] = d['cwd']


def index_line(d, ctx, meta, sidechain):
    """供索引器调用的统一行解析入口：更新元信息，返回 (rec 元组或 None, 用量或 None)。"""
    update_meta(d, ctx, meta)
    uid = d.get('uuid')
    if not uid:
        return None, None
    kind, data, text, tool = parse_record(d, sidechain)
    return (uid, d.get('parentUuid'), d.get('sessionId'), kind, data, text, tool), usage(d)


def finalize_meta(ctx, meta, last_ts):
    ctx['ts'] = last_ts
    meta['title'] = ctx.get('agent_name') or ctx.get('custom_title') or ctx.get('ai_title') or ctx.get('summary') or None
