"""账号与多份会话清单（multi-claude）、Codex 与 Gemini 的记录、用量和费用、总的统计、实时更新用到的接口。"""
import base64
import json
import os
import socket
import sqlite3

from sessiontool import gemini, pricing, render, stats
from sessiontool.details import load_image, load_tool
from sessiontool.export import export_html
from sessiontool.sessions import Catalog
from test_core import PNG, Case, asst, ts, user

TID = '01a181a5-33c8-7153-aeed-e07609968ed2'
GID = '71727329-fc51-4de2-a5e8-1805a6dcf1df'
GSUB = 'aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb'
GCLI = 'cccccccc-2222-4333-8444-dddddddddddd'


def reply(uuid, parent, mid, text, n, sid, model='claude-opus-5-5', out=100, cw1h=500, effort='max', **extra):
    usage = {'input_tokens': 10, 'output_tokens': out, 'cache_read_input_tokens': 1000, 'cache_creation_input_tokens': cw1h,
             'cache_creation': {'ephemeral_1h_input_tokens': cw1h, 'ephemeral_5m_input_tokens': 0},
             'server_tool_use': {'web_search_requests': 0}, 'output_tokens_details': {'thinking_tokens': 7}}
    return asst(uuid, parent, text, n, sid, effort=effort, **dict(extra, message={
        'role': 'assistant', 'id': mid, 'model': model, 'content': [{'type': 'text', 'text': text}], 'usage': usage}))


def context(uuid, parent, n, sid, email=None, org=None):
    a = {'type': 'session_context', 'context': {'userEmail': "The user's email address is %s. Use it only to identify." % email}} \
        if email else {'type': 'credential_org', 'organizationUuid': org}
    return {'type': 'attachment', 'uuid': uuid, 'parentUuid': parent, 'timestamp': ts(n), 'sessionId': sid, 'attachment': a}


def cx(n, typ, payload):
    return {'timestamp': ts(n), 'type': typ, 'payload': payload}


def tokens(total, inp, cached, out):
    usage = {'input_tokens': inp, 'cached_input_tokens': cached, 'output_tokens': out, 'reasoning_output_tokens': 3,
             'total_tokens': total}
    return {'type': 'token_count', 'info': {'total_token_usage': dict(usage, total_tokens=total), 'last_token_usage': usage}}


class StoreCase(Case):
    def manifest(self, store, acct, org, sid, cli, **extra):
        d = os.path.join(store, acct, org)
        os.makedirs(d, exist_ok=True)
        r = {'sessionId': sid, 'cliSessionId': cli, 'title': sid, 'cwd': 'C:\\work\\proj', 'createdAt': 1, 'lastActivityAt': 1}
        r.update(extra)
        with open(os.path.join(d, sid + '.json'), 'w', encoding='utf-8') as f:
            json.dump(r, f)

    def open_with(self, stores, profile=None):
        if profile:
            with open(os.path.join(self.tmp.name, 'claude.json'), 'w', encoding='utf-8') as f:
                json.dump(profile, f)
        self.app = None
        from sessiontool.server import App
        from sessiontool.sources import Sources
        self.app = App(Sources(root=self.root, stores=stores, home=os.path.join(self.tmp.name, 'home'),
                               codex=os.path.join(self.tmp.name, 'codex'), gemini=os.path.join(self.tmp.name, 'gemini'),
                               profile=os.path.join(self.tmp.name, 'claude.json')))
        self.app.catalog.refresh(force=True)
        return self.app.catalog


class AccountTest(StoreCase):
    def test_accounts_come_from_the_store_layout_logins_and_transcripts(self):
        main, work = os.path.join(self.tmp.name, 'main'), os.path.join(self.tmp.name, 'work')
        self.write('aaaa1111', [user('u1', None, '第一个', 1, 'aaaa1111'), context('c1', 'u1', 2, 'aaaa1111', email='a@example.com'),
                                context('c2', 'c1', 3, 'aaaa1111', org='org-a')])
        self.write('bbbb2222', [user('u1', None, '第二个', 4, 'bbbb2222')])
        self.write('cccc3333', [user('u1', None, '终端里的', 5, 'cccc3333'), context('c1', 'u1', 6, 'cccc3333', email='b@example.com')])
        self.manifest(main, 'acct-a', 'org-a', 'local_s1', 'aaaa1111', lastActivityAt=10)
        # multi-claude 的配置是从普通应用复制来的：同一个会话两边都有，取最近活动的那份
        self.manifest(work, 'acct-a', 'org-a', 'local_s1', 'aaaa1111', lastActivityAt=5)
        self.manifest(work, 'acct-b', 'org-b', 'local_s2', 'bbbb2222', lastActivityAt=7)
        cat = self.open_with([(main, ''), (work, 'work')], {'oauthAccount': {'accountUuid': 'acct-b', 'emailAddress': 'b@example.com'}})
        by = {s.id: s for s in cat.sessions}
        self.assertEqual(sorted(by), ['file_cccc3333', 'local_s1', 'local_s2'])
        self.assertEqual((by['local_s1'].account, by['local_s1'].org, by['local_s1'].store), ('acct-a', 'org-a', ''))
        self.assertEqual((by['local_s2'].account, by['local_s2'].store), ('acct-b', 'work'))
        self.assertEqual(by['file_cccc3333'].account, 'acct-b')        # 记录里写着的邮箱认出了是哪个账号
        self.assertEqual(cat.accounts['acct-a']['name'], 'a')
        self.assertEqual((cat.accounts['acct-b']['name'], cat.accounts['acct-b']['email']), ('b', 'b@example.com'))
        info = json.loads(json.dumps(cat.info(by['local_s2'])))
        self.assertEqual((info['account']['email'], info['store']), ('b@example.com', 'work'))
        page = self.app.index_html()
        self.assertIn('data-acct="acct-a"', page)
        self.assertIn('details class="menu acct-dd" id="ac"', page)
        self.assertIn('class="modes" data-page="list"', page)
        self.assertLess(page.index('id="ac"'), page.index('id="pj"'))
        self.assertLess(page.index('id="pj"'), page.index('id="ar"'))
        self.assertIn('<i></i>b</span>', page)                          # 标题旁的账号标签
        status, body, _ = self.serve()('/s/' + by['local_s1'].page)
        self.assertIn('class="acct"', body.decode())


class CodexTest(StoreCase):
    def rollout(self, lines, name=TID):
        d = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '01', '01')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'rollout-2026-01-01T00-00-00-%s.jsonl' % name), 'a', encoding='utf-8', newline='\n') as f:
            for r in lines:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def build(self):
        img = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
        patch = '*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n*** Add File: src/b.py\n+z\n*** End Patch'
        self.rollout([
            cx(0, 'session_meta', {'id': TID, 'cwd': 'C:\\work\\cxproj', 'originator': 'codex_cli_rs', 'cli_version': '0.21.0',
                                   'creator_account_id': 'acct-x', 'git': {'branch': 'main'}}),
            cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': '<environment_context>\n  <cwd>C:\\work</cwd>\n</environment_context>'}]}),
            cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': '把测试修好'}, {'type': 'input_image', 'image_url': img}]}),
            cx(1, 'event_msg', {'type': 'user_message', 'message': '把测试修好'}),
            cx(2, 'turn_context', {'cwd': 'C:\\work\\cxproj', 'model': 'gpt-5-codex', 'effort': 'high'}),
            cx(3, 'response_item', {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': '**先看测试**'}],
                                    'encrypted_content': 'xx'}),
            cx(4, 'response_item', {'type': 'function_call', 'name': 'shell', 'call_id': 'call_1',
                                    'arguments': json.dumps({'command': ['bash', '-lc', 'pytest -q'], 'workdir': 'C:\\work'})}),
            cx(5, 'response_item', {'type': 'function_call_output', 'call_id': 'call_1',
                                    'output': json.dumps({'output': '1 failed', 'metadata': {'exit_code': 1}})}),
            cx(5, 'event_msg', tokens(1050, 1000, 800, 50)),
            cx(5, 'event_msg', tokens(1050, 1000, 800, 50)),         # 同一次回复的事件记了两遍
            cx(5, 'event_msg', tokens(1050, 0, 0, 0)),               # 同累计总数下的空补报，不能覆盖真实用量
            cx(6, 'response_item', {'type': 'custom_tool_call', 'name': 'apply_patch', 'call_id': 'call_2', 'input': patch}),
            cx(7, 'response_item', {'type': 'custom_tool_call_output', 'call_id': 'call_2', 'output': 'Success'}),
            cx(8, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '测试修好了。'}]}),
            cx(8, 'event_msg', tokens(3150, 2000, 1500, 100)),
            cx(9, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '再跑一次'}]}),
            cx(10, 'event_msg', {'type': 'turn_aborted', 'reason': 'interrupted'})])
        self.write('aaaa1111', [user('u1', None, 'Claude 这边也修好', 1, 'aaaa1111')])
        return self.open()

    def test_rollout_becomes_a_session_like_claude_ones(self):
        cat = self.build()
        s = [x for x in cat.sessions if x.src == 'codex'][0]
        c = cat.content(s)
        self.assertEqual((s.page, s.proj, s.model, s.effort, s.version), ('e0760996', 'cxproj', 'gpt-5-codex', 'high', '0.21.0'))
        self.assertEqual(c['title'], '把测试修好')
        self.assertEqual([it['kind'] for it in c['items']], ['user', 'think', 'tools', 'asst', 'user', 'stop'])
        prompt = c['items'][0]
        self.assertEqual(load_image(self.app.index, prompt['imgs'][0]), (PNG, 'image/png'))
        shell, patch = c['items'][2]['tools']
        self.assertEqual((shell['name'], shell['hint'], shell['error']), ('shell', 'pytest -q', True))
        self.assertEqual((patch['name'], patch['hint']), ('apply_patch', 'src/a.py'))
        self.assertEqual([p for p, _, _ in c['changed']], ['src/a.py', 'src/b.py'])
        d = load_tool(self.app.index, self.app.sources, shell['use'], shell['res'])
        self.assertEqual((d['input']['command'], d['result'], d['error']), (['bash', '-lc', 'pytest -q'], '1 failed', True))
        u = c['usage']
        self.assertEqual((u['n'], u['input'], u['cache_read'], u['output']), (2, 700, 2300, 150))
        self.assertAlmostEqual(u['cost'], (700 * 1.25 + 2300 * 0.125 + 150 * 10) / 1e6, places=6)
        info = cat.info(s)
        self.assertEqual((info['resume'], info['link'], info['id']), ('codex resume ' + TID, None, None))
        page = render.session_page(s, c, render.ServerMode(), info=info)
        self.assertIn('<b>Codex</b>', page)
        self.assertIn('<details class="fold think" open>', page)
        self.assertIn('<main><div class="bar">', page)
        self.assertIn('<div class="page"><header class="head">', page)
        idx_html = self.app.index_html()
        self.assertIn('class="seg srcs"', idx_html)
        self.assertIn('class="src-all" data-s="all"', idx_html)
        self.assertIn('<div class="side-h">账号</div><details class="menu acct-dd" id="ac">', idx_html)
        self.assertIn('<main><div class="page">', idx_html)
        stats_html = render.stats_page(cat.sessions)
        self.assertIn('class="modes" data-page="stats"', stats_html)
        self.assertIn('<details class="menu acct-dd" id="acct">', stats_html)
        self.assertNotIn('<select id="acct">', stats_html)
        self.assertIn('<main><div class="page">', stats_html)
        self.assertIn('id="digest"', stats_html)
        self.assertNotIn('side-note', stats_html)
        self.assertEqual([g['session'].src for g in cat.search('修好')], ['codex', 'claude'])
        self.assertEqual([g['session'].src for g in cat.search('修好', src='claude')], ['claude'])
        self.assertIn('codex', render.session_markdown(s, c).lower())

    def test_thread_names_archive_and_the_logged_in_email(self):
        db = os.path.join(self.tmp.name, 'codex', 'state_5.sqlite')
        os.makedirs(os.path.dirname(db), exist_ok=True)
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE threads(id TEXT, title TEXT, name TEXT, archived INT, model TEXT, creator_account_id TEXT)')
        con.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)', (TID, '# 很长的首问\n第二行', None, 1, 'gpt-6.1-sol', 'acct-x'))
        con.commit()
        con.close()
        claims = base64.urlsafe_b64encode(json.dumps({'email': 'me@example.com', 'https://api.openai.com/auth': {
            'chatgpt_account_id': 'acct-x'}}).encode()).decode().rstrip('=')
        with open(os.path.join(self.tmp.name, 'codex', 'auth.json'), 'w', encoding='utf-8') as f:
            json.dump({'tokens': {'id_token': 'h.%s.s' % claims, 'access_token': 'secret'}}, f)
        cat = self.build()
        s = [x for x in cat.sessions if x.src == 'codex'][0]
        self.assertEqual((cat.content(s)['title'], s.archived, s.model), ('很长的首问', True, 'gpt-6.1-sol'))
        self.assertEqual(cat.account(s)['name'], 'me')

    def test_rollout_read_in_pieces_gives_the_same_result(self):
        cat = self.build()
        s = [x for x in cat.sessions if x.src == 'codex'][0]
        before = [it['kind'] for it in cat.content(s)['items']]
        self.rollout([cx(11, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '又跑了一次'}]}),
                      cx(12, 'event_msg', tokens(4000, 800, 0, 50))])
        cat.refresh(force=True)
        s = [x for x in cat.sessions if x.src == 'codex'][0]
        c = cat.content(s)
        self.assertEqual([it['kind'] for it in c['items']], before + ['asst'])
        self.assertEqual(c['usage']['n'], 3)
        fresh = Catalog(self.app.index)               # 增量合并的结果和从头合并的一样
        fresh.refresh(force=True)
        self.assertEqual([(it['kind'], it.get('text')) for it in fresh.content(fresh.by_page[s.page])['items']],
                         [(it['kind'], it.get('text')) for it in c['items']])

    def test_codex_titles_injected_context_and_fast_tier(self):
        tid2 = '01a181a5-33c8-7153-aeed-e07609968ed3'
        codex_dir = os.path.join(self.tmp.name, 'codex')
        os.makedirs(codex_dir, exist_ok=True)
        with open(os.path.join(codex_dir, 'session_index.jsonl'), 'w', encoding='utf-8') as f:
            f.write(json.dumps({'id': TID, 'thread_name': '索引里的自定义标题'}) + '\n')
        db = os.path.join(codex_dir, 'state_5.sqlite')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE threads(id TEXT, title TEXT, name TEXT, archived INT)')
        # SQLite 里的 name 是空字符串时不能盖掉 session_index.jsonl 里的非空名字；注入文本也不能拿来当标题
        con.execute('INSERT INTO threads VALUES(?,?,?,?)',
                    (TID, '<permissions instructions>\nallow all\n</permissions instructions>', '', 0))
        con.execute('INSERT INTO threads VALUES(?,?,?,?)',
                    (tid2, '<permissions instructions>\nsandbox\n</permissions instructions>', '', 0))
        con.commit()
        con.close()
        self.rollout([
            cx(0, 'session_meta', {'id': TID, 'cwd': 'C:\\work\\cxproj'}),
            cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': '<permissions instructions>\nallow all\n</permissions instructions>'}]}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': 'Approved command prefix saved: `git status`'}]}),
            cx(3, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '/model'}]}),
            cx(4, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '修复标题显示'}]}),
            cx(5, 'turn_context', {'cwd': 'C:\\work\\cxproj', 'model': 'gpt-6-astra', 'effort': 'high', 'service_tier': 'priority'}),
            cx(6, 'event_msg', tokens(1100, 1000, 800, 100))], name=TID)
        self.rollout([
            cx(0, 'session_meta', {'id': tid2, 'cwd': 'C:\\work\\cxproj'}),
            cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': '<permissions instructions>\nsandbox\n</permissions instructions>'}]}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '/status'}]}),
            cx(3, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '真正的提问内容'}]})],
            name=tid2)
        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        c1, c2 = cat.content(by['codex_' + TID]), cat.content(by['codex_' + tid2])
        self.assertEqual((c1['title'], c1['first_prompt']), ('索引里的自定义标题', '修复标题显示'))
        self.assertEqual(self.texts(c1['items'], 'user'), ['/model', '修复标题显示'])
        # gpt-6-astra 在 priority (fast) 档位下按 2 倍计价：(200*10 + 800*1 + 100*50) * 2 / 1e6
        self.assertAlmostEqual(c1['usage']['cost'], (200 * 10 + 800 * 1 + 100 * 50) * 2 / 1e6, places=8)
        self.assertEqual((c2['title'], c2['first_prompt']), ('真正的提问内容', '真正的提问内容'))
        self.rollout([{'timestamp': ts(4), 'type': 'thread_name', 'payload': {'thread_name': '流式改名'}}], name=tid2)
        cat.refresh(force=True)
        self.assertEqual(cat.content({s.id: s for s in cat.sessions}['codex_' + tid2])['title'], '流式改名')

    def test_codex_subagents_settings_granular_approval_tools_and_quota(self):
        parent_id = '01a20e11-b340-7650-a3fe-13191c824313'
        child_id = '01a20e11-c999-7650-a3fe-13191c824399'
        codex_dir = os.path.join(self.tmp.name, 'codex')
        os.makedirs(codex_dir, exist_ok=True)
        db = os.path.join(codex_dir, 'state_5.sqlite')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE threads(id TEXT, title TEXT, name TEXT, archived INT, approval_mode TEXT, '
                    'source TEXT, agent_nickname TEXT, creator_account_id TEXT)')
        con.execute('CREATE TABLE thread_spawn_edges(parent_thread_id TEXT, child_thread_id TEXT, status TEXT)')
        granular = json.dumps({'granular': {'sandbox_approval': False, 'request_permissions': True}})
        sub_src = json.dumps({'subagent': {'thread_spawn': {
            'parent_thread_id': parent_id, 'depth': 1, 'agent_path': '/root/inference', 'agent_nickname': 'Hooke'}}})
        con.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)',
                    (parent_id, '父线程', 'Codex 主任务', 0, granular, 'exec', None, 'acct-cx'))
        con.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)',
                    (child_id, '子线程', '', 0, 'never', sub_src, 'Hooke', 'acct-cx'))
        con.execute('INSERT INTO thread_spawn_edges VALUES(?,?,?)', (parent_id, child_id, 'open'))
        con.commit()
        con.close()

        win_patch = '*** Begin Patch\n*** Update File: src\\win\\mod.py\n@@\n-a\n+b\n*** End Patch'
        rl = {'primary': {'used_percent': 42.5, 'window_minutes': 10080, 'resets_at': 1800000000},
              'secondary': {'used_percent': 15.0, 'window_minutes': 300, 'resets_at': 1799000000}}
        tok_with_rl = dict(tokens(1050, 1000, 800, 50), rate_limits=rl)
        self.rollout([
            cx(0, 'session_meta', {'id': parent_id, 'cwd': 'C:\\work\\cxsub', 'originator': 'codex_exec', 'creator_account_id': 'acct-cx'}),
            cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '调度子代理'}]}),
            cx(2, 'event_msg', {'type': 'thread_settings_applied', 'thread_settings': {
                'model': 'gpt-6.2-astra', 'reasoning_effort': 'ultra', 'service_tier': 'priority', 'approval_policy': {'granular': {}}}}),
            cx(3, 'response_item', {'type': 'custom_tool_call', 'name': 'exec', 'call_id': 'c_spawn',
                                    'input': '// spawn worker\nawait spawn({ role: "worker" })'}),
            cx(4, 'response_item', {'type': 'custom_tool_call_output', 'call_id': 'c_spawn', 'output': 'spawned ' + child_id}),
            cx(5, 'response_item', {'type': 'function_call', 'name': 'wait', 'call_id': 'c_wait',
                                    'arguments': json.dumps({'cell_id': 2, 'yield_time_ms': 10000})}),
            cx(6, 'response_item', {'type': 'function_call', 'name': 'sleep', 'call_id': 'c_sleep',
                                    'arguments': json.dumps({'duration_ms': 5000})}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'send_message_to_user_async', 'call_id': 'c_msg',
                                    'arguments': json.dumps({'message': '正在处理中'})}),
            cx(8, 'response_item', {'type': 'function_call', 'name': 'request_user_input_async', 'call_id': 'c_ask',
                                    'arguments': json.dumps({'questions': [{'question': '继续吗？'}]})}),
            cx(9, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'c_sp2',
                                    'arguments': json.dumps({'task_name': 'inference', 'message': '跑推理检查'})}),
            cx(9, 'response_item', {'type': 'function_call_output', 'call_id': 'c_sp2',
                                    'output': json.dumps({'task_name': '/root/inference'})}),
            cx(9, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'c_sm2',
                                    'arguments': json.dumps({'target': '/root/inference', 'message': '汇报进度'})}),
            cx(9, 'response_item', {'type': 'custom_tool_call', 'name': 'apply_patch', 'call_id': 'c_pat', 'input': win_patch}),
            cx(10, 'event_msg', tok_with_rl),
            # 超过 1 小时后的新快照只有 7 天窗口，不应把旧的 5 小时窗口硬带过来；window_minutes=0 也不应误判为 5 小时窗口
            {'timestamp': '2026-01-02T00:00:00.000Z', 'type': 'event_msg', 'payload': dict(
                tokens(1200, 100, 50, 20), rate_limits={
                    'primary': {'used_percent': 55.0, 'window_minutes': 10080, 'resets_at': 1800000000},
                    'secondary': {'used_percent': 0.0, 'window_minutes': 0},
                    'plan_type': 'prolite',
                    'credits': {'has_credits': True, 'unlimited': False, 'balance': '25.50'},
                })},
        ], name=parent_id)
        self.rollout([
            cx(0, 'session_meta', {'id': child_id, 'cwd': 'C:\\work\\cxsub', 'source': json.loads(sub_src)}),
            cx(1, 'turn_context', {'model': 'gpt-6.2-sol', 'effort': 'high'}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '子代理干活'}]}),
            cx(3, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '子代理完成'}]}),
            cx(4, 'event_msg', tokens(600, 500, 300, 100)),
        ], name=child_id)

        cat = self.open()
        self.assertEqual(len(cat.sessions), 1)
        s = cat.sessions[0]
        self.assertEqual((s.permission, s.model, s.effort), ('granular', 'gpt-6.2-astra', 'ultra'))
        self.assertIs(cat.agent_owner(child_id), s)
        c = cat.content(s)
        # 父会话用量聚合子代理用量（主 2 次 + 子代理 1 次 = 3 次）
        self.assertEqual(c['usage']['n'], 3)
        self.assertEqual([p for p, _, _ in c['changed']], ['src\\win\\mod.py'])
        tools = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']]
        self.assertEqual(tools[0]['agent'], child_id)
        by_name = {t['name']: t for t in tools}
        # Codex 新版 spawn_agent / send_message 通过 agent_path ('/root/inference') 匹配子代理并生成内联链接
        self.assertEqual(by_name['spawn_agent']['agent'], child_id)
        self.assertEqual(by_name['send_message']['agent'], child_id)
        hints = {t['name']: t['hint'] for t in tools}
        self.assertEqual(hints['wait'], 'cell 2 · 10s')
        self.assertEqual(hints['sleep'], '5s')
        self.assertEqual(hints['send_message_to_user_async'], '正在处理中')
        self.assertEqual(hints['request_user_input_async'], '继续吗？')
        self.assertEqual(hints['spawn_agent'], 'inference: 跑推理检查')
        self.assertEqual(hints['send_message'], '/root/inference: 汇报进度')
        info = cat.info(s)
        self.assertEqual(info['subagents'], [{'id': child_id, 'name': 'inference', 'model': 'GPT-6.2 Sol', 'cost': 0.00143}])
        page = render.session_page(s, c, render.ServerMode(cat.agents, cat.agent_labels), info=info)
        self.assertIn('href="/agent/%s"' % child_id, page)
        self.assertIn('查看子代理（inference）→', page)
        # Codex 子代理页自带模型、推理强度、用量与详情抽屉
        ag_info = cat.agent_info(child_id)
        self.assertEqual((ag_info['model'], ag_info['effort'], ag_info['agent_path'], ag_info['usage']['n']),
                         ('gpt-6.2-sol', 'high', '/root/inference', 1))
        # Codex rate_limits 额度出现在统计页（src='codex' 与 全部），且跨天不继承旧的 5 小时窗口，并保留套餐、重置时间与余额
        st = stats.compute(cat, src='codex')
        self.assertEqual(len(st['quota']), 1)
        q0 = st['quota'][0]
        self.assertEqual((q0['src'], q0['five_hour'], q0['seven_day'], q0['plan'], q0['credits']),
                         ('codex', None, 55.0, 'Pro Lite', 25.5))
        self.assertEqual([(w['id'], w['used'], w['reset']) for w in q0['windows']], [('7d', 55.0, 1800000000000)])
        self.assertEqual(q0['trend_mode'], 'last_active')
        self.assertGreaterEqual(len(q0['trend']), 2)

    def test_codex_0177_token_usage_record_agent_message_and_tools(self):
        parent_id = '01a270eb-1111-7000-8000-000000000001'
        child_id = '01a27315-2222-7000-8000-000000000002'
        sub_src = {'subagent': {'thread_spawn': {
            'parent_thread_id': parent_id, 'depth': 1, 'agent_path': '/root/models', 'agent_nickname': 'Boyle'}}}
        js_patch = "await tools.apply_patch('*** Begin Patch\\n*** Update File: src/new_v2.py\\n@@\\n-a\\n+b\\n*** End Patch')"
        self.rollout([
            cx(0, 'session_meta', {'id': parent_id, 'cwd': 'C:\\work\\cx177', 'originator': 'Codex Desktop',
                                   'cli_version': '0.177.4', 'creator_account_id': 'acct-cx177'}),
            cx(1, 'turn_context', {'model': 'gpt-6.3-astra', 'effort': 'max'}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '执行多代理升级'}]}),
            cx(3, 'response_item', {'type': 'function_call', 'name': 'js', 'call_id': 'c_js1',
                                    'arguments': json.dumps({'title': '检查模块状态', 'code': 'console.log(1)'})}),
            cx(4, 'response_item', {'type': 'function_call', 'name': 'js', 'call_id': 'c_js2',
                                    'arguments': json.dumps({'code': js_patch})}),
            cx(5, 'response_item', {'type': 'function_call', 'name': 'wait_agent', 'call_id': 'c_wa',
                                    'arguments': json.dumps({'timeout_ms': 30000})}),
            cx(6, 'response_item', {'type': 'function_call', 'name': 'list_agents', 'call_id': 'c_la', 'arguments': '{}'}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'list_agent_models', 'call_id': 'c_lm', 'arguments': '{}'}),
            # 正常 API 调用：先有 token_usage_record，再有重复的 token_count（不能重复计费，但额度仍要记）
            cx(8, 'token_usage_record', {
                'response_id': 'resp_001', 'model': 'gpt-6.3-astra',
                'usage': {'input_tokens': 100000, 'cached_input_tokens': 80000, 'cache_write_input_tokens': 10000,
                          'output_tokens': 5000, 'reasoning_output_tokens': 1200, 'total_tokens': 105000},
                'thread_token_usage': {'total_tokens': 105000}}),
            cx(9, 'event_msg', dict(tokens(105000, 100000, 80000, 5000), rate_limits={
                'primary': {'used_percent': 33.0, 'window_minutes': 10080, 'resets_at': 1800000000},
                'plan_type': 'prolite'})),
            cx(10, 'event_msg', tokens(105000, 100000, 80000, 5000)),
            # 上下文压缩调用：token_count 将 last_token_usage 清零，仅 token_usage_record 保留真实压缩消耗
            cx(11, 'token_usage_record', {
                'response_id': 'resp_002', 'model': 'gpt-6.3-astra',
                'usage': {'input_tokens': 200000, 'cached_input_tokens': 190000, 'cache_write_input_tokens': 0,
                          'output_tokens': 4000, 'reasoning_output_tokens': 0, 'total_tokens': 204000},
                'thread_token_usage': {'total_tokens': 309000}}),
            cx(12, 'event_msg', {'type': 'token_count', 'info': {
                'last_token_usage': {'input_tokens': 0, 'cached_input_tokens': 0, 'output_tokens': 0, 'total_tokens': 30000},
                'total_token_usage': {'total_tokens': 105000}}}),
            # Codex 0.177+ 子代理回报消息（response_item: agent_message）
            cx(13, 'response_item', {'type': 'agent_message', 'id': 'am_1', 'author': '/root/models', 'recipient': '/root',
                                     'content': [{'type': 'input_text', 'text': '模型模块回归全部通过'},
                                                 {'type': 'encrypted_content', 'encrypted_content': 'enc'}]}),
            cx(14, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '全部完成'}]}),
        ], name=parent_id)
        self.rollout([
            cx(0, 'session_meta', {'id': child_id, 'cwd': 'C:\\work\\cx177', 'source': sub_src}),
            cx(1, 'turn_context', {'model': 'gpt-6.3-astra', 'effort': 'high'}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '检查模型'}]}),
            cx(3, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '已通过'}]}),
        ], name=child_id)

        cat = self.open()
        self.assertEqual(len(cat.sessions), 1)
        s = cat.sessions[0]
        self.assertEqual((s.origin, s.version, s.model, s.effort), ('Codex Desktop', '0.177.4', 'gpt-6.3-astra', 'max'))
        c = cat.content(s)
        u = c['usage']
        # 2 次 API 调用（含压缩），未缓存输入 (10k + 10k)=20k，读缓存 270k，写缓存 10k，输出 9k，零未计价
        self.assertEqual((u['n'], u['unpriced'], u['input'], u['cache_read'], u['cache_write'], u['output'], u['thinking']),
                         (2, 0, 20000, 270000, 10000, 9000, 1200))
        expected = (20000 * 8 + 9000 * 40 + 270000 * 0.4 + 10000 * 10) / 1e6
        self.assertAlmostEqual(u['cost'], expected, places=7)
        tools = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']]
        by_name = {t['name']: t['hint'] for t in tools}
        self.assertEqual(by_name['js'], '检查模块状态')
        self.assertEqual(by_name['apply_patch'], 'src/new_v2.py')
        self.assertEqual(by_name['wait_agent'], '30s')
        self.assertEqual(by_name['list_agents'], '全部子代理')
        self.assertEqual(by_name['list_agent_models'], '可用模型列表')
        self.assertEqual([p for p, _, _ in c['changed']], ['src/new_v2.py'])
        notes = [it for it in c['items'] if it['kind'] == 'note']
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]['origin'], notes[0]['agents']), ('peer', [child_id]))
        self.assertIn('[/root/models → /root]', notes[0]['text'])
        self.assertIn('模型模块回归全部通过', notes[0]['text'])
        page = render.session_page(s, c, render.ServerMode(cat.agents, cat.agent_labels), info=cat.info(s))
        self.assertIn('子代理消息 ·', page)
        self.assertNotIn('note-group', page)
        self.assertIn('href="/agent/%s"' % child_id, page)
        st = stats.compute(cat, src='codex')
        self.assertEqual(len(st['quota']), 1)
        self.assertEqual((st['quota'][0]['seven_day'], st['quota'][0]['plan']), (33.0, 'Pro Lite'))

    def test_codex_paginated_multi_segment_rollouts_subagent_segments_and_fork(self):
        # 1) 复现 Codex 0.177.4 分页多段 rollout：
        #    F1 (<tid>.jsonl) 含前两轮完整对话 + 2 次 token_usage_record，末尾 off >= cutoff 为被中断改写的第 3 轮；
        #    F2 (<tid>_<seg_id>.jsonl) session_meta 带相同 id、history_mode='paginated'、history_base.end_byte_offset=cutoff；
        #    同时包含一个同样分页为 2 段文件的子代理 + 一个跨线程复刻的子会话。
        tid_main = '01a27586-4045-7bb1-9e32-f54f41fee0a1'
        seg2_id = '01a275d6-5ef5-74e0-83a1-7f924efb67f8'
        sub_tid = '01a275aa-1111-7000-8000-0000000000aa'
        sub_seg2 = '01a275bb-2222-7000-8000-0000000000bb'
        fork_tid = '01a27600-3333-7000-8000-0000000000cc'

        d1 = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '12', '15')
        d2 = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '12', '16')
        os.makedirs(d1, exist_ok=True)
        os.makedirs(d2, exist_ok=True)

        f1_trunk = [
            {'timestamp': '2026-12-15T17:07:42.000Z', 'type': 'session_meta',
             'payload': {'id': tid_main, 'cwd': 'C:\\work\\paginated', 'originator': 'Codex Desktop',
                         'cli_version': '0.177.4', 'creator_account_id': 'acct-pg'}},
            {'timestamp': '2026-12-15T17:07:43.000Z', 'type': 'turn_context',
             'payload': {'model': 'gpt-6.3-astra', 'effort': 'high'}},
            {'timestamp': '2026-12-15T17:08:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '第一轮首段提问 UniqueSegOne'}]}},
            {'timestamp': '2026-12-15T17:10:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '第一轮首段回答'}]}},
            {'timestamp': '2026-12-15T17:10:01.000Z', 'type': 'token_usage_record',
             'payload': {'response_id': 'resp_f1_1', 'model': 'gpt-6.3-astra',
                         'usage': {'input_tokens': 10000, 'cached_input_tokens': 0, 'output_tokens': 1000, 'total_tokens': 11000}}},
            {'timestamp': '2026-12-15T18:00:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '第二轮首段提问'}]}},
            {'timestamp': '2026-12-15T18:06:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '第二轮首段回答'}]}},
            {'timestamp': '2026-12-15T18:06:01.000Z', 'type': 'token_usage_record',
             'payload': {'response_id': 'resp_f1_2', 'model': 'gpt-6.3-astra',
                         'usage': {'input_tokens': 20000, 'cached_input_tokens': 10000, 'output_tokens': 2000, 'total_tokens': 22000}}},
        ]
        f1_tail = [
            {'timestamp': '2026-12-15T18:31:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '被中断改写的第三轮旧问法 RewoundOldAsk'}]}},
            {'timestamp': '2026-12-15T18:31:05.000Z', 'type': 'response_item',
             'payload': {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': '旧分支思考'}]}},
            {'timestamp': '2026-12-15T18:31:10.000Z', 'type': 'event_msg',
             'payload': {'type': 'turn_aborted', 'reason': 'interrupted'}},
        ]
        f1_path = os.path.join(d1, 'rollout-2026-12-15T01-07-42-%s.jsonl' % tid_main)
        trunk_bytes = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in f1_trunk).encode('utf-8')
        tail_bytes = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in f1_tail).encode('utf-8')
        cutoff = len(trunk_bytes)
        with open(f1_path, 'wb') as f:
            f.write(trunk_bytes + tail_bytes)

        f2_path = os.path.join(d2, 'rollout-2026-12-15T02-35-13-%s_%s.jsonl' % (tid_main, seg2_id))
        f2_lines = [
            {'timestamp': '2026-12-15T18:35:13.000Z', 'type': 'session_meta',
             'payload': {'id': tid_main, 'cwd': 'C:\\work\\paginated', 'originator': 'Codex Desktop',
                         'cli_version': '0.177.5', 'history_mode': 'paginated',
                         'history_base': {'thread_id': tid_main, 'end_ordinal_exclusive': len(f1_trunk), 'end_byte_offset': cutoff}}},
            {'timestamp': '2026-12-15T18:35:14.000Z', 'type': 'turn_context',
             'payload': {'model': 'gpt-6.3-astra', 'effort': 'max'}},
            {'timestamp': '2026-12-15T18:35:20.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '第三轮改写后新问法 UniqueSegTwo'}]}},
            {'timestamp': '2026-12-15T18:40:00.000Z', 'type': 'response_item',
             'payload': {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_sub',
                         'arguments': json.dumps({'task_name': 'auditor', 'message': '审计多段'})}},
            {'timestamp': '2026-12-15T18:40:02.000Z', 'type': 'response_item',
             'payload': {'type': 'function_call_output', 'call_id': 'sp_sub',
                         'output': json.dumps({'task_name': '/root/auditor'})}},
            {'timestamp': '2026-12-15T18:45:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '第三轮新回答完成'}]}},
            {'timestamp': '2026-12-15T18:45:01.000Z', 'type': 'token_usage_record',
             'payload': {'response_id': 'resp_f2_1', 'model': 'gpt-6.3-astra',
                         'usage': {'input_tokens': 30000, 'cached_input_tokens': 20000, 'output_tokens': 3000, 'total_tokens': 33000}}},
        ]
        with open(f2_path, 'w', encoding='utf-8', newline='\n') as f:
            for r in f2_lines:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        # 2) 子代理同样分为 2 段分页文件（尾部仅同文中断重试，验证空/原样重试不生成冗余旧分支，且父会话子代理计数仍为 1）
        sub_meta = {'subagent': {'thread_spawn': {
            'parent_thread_id': tid_main, 'depth': 1, 'agent_path': '/root/auditor', 'agent_nickname': 'Auditor'}}}
        sf1_trunk = [
            {'timestamp': '2026-12-15T18:40:05.000Z', 'type': 'session_meta',
             'payload': {'id': sub_tid, 'cwd': 'C:\\work\\paginated', 'source': sub_meta}},
            {'timestamp': '2026-12-15T18:40:06.000Z', 'type': 'turn_context',
             'payload': {'model': 'gpt-6.2-sol', 'effort': 'high'}},
            {'timestamp': '2026-12-15T18:40:10.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '子代理首段任务'}]}},
            {'timestamp': '2026-12-15T18:41:00.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '子代理首段完成'}]}},
            {'timestamp': '2026-12-15T18:41:01.000Z', 'type': 'token_usage_record',
             'payload': {'response_id': 'resp_sub_1', 'model': 'gpt-6.2-sol',
                         'usage': {'input_tokens': 4000, 'cached_input_tokens': 0, 'output_tokens': 400, 'total_tokens': 4400}}},
        ]
        sf1_retry = [
            {'timestamp': '2026-12-15T18:41:30.000Z', 'type': 'response_item',
             'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '子代理次段同文重试'}]}},
            {'timestamp': '2026-12-15T18:41:31.000Z', 'type': 'event_msg',
             'payload': {'type': 'turn_aborted', 'reason': 'interrupted'}},
        ]
        sf1_b = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in sf1_trunk).encode('utf-8')
        sf1_rb = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in sf1_retry).encode('utf-8')
        with open(os.path.join(d1, 'rollout-2026-12-15T02-40-05-%s.jsonl' % sub_tid), 'wb') as f:
            f.write(sf1_b + sf1_rb)
        with open(os.path.join(d2, 'rollout-2026-12-15T02-42-00-%s_%s.jsonl' % (sub_tid, sub_seg2)), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                {'timestamp': '2026-12-15T18:42:00.000Z', 'type': 'session_meta',
                 'payload': {'id': sub_tid, 'cwd': 'C:\\work\\paginated', 'source': sub_meta, 'history_mode': 'paginated',
                             'history_base': {'thread_id': sub_tid, 'end_byte_offset': len(sf1_b)}}},
                {'timestamp': '2026-12-15T18:42:05.000Z', 'type': 'response_item',
                 'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '子代理次段同文重试'}]}},
                {'timestamp': '2026-12-15T18:43:00.000Z', 'type': 'response_item',
                 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '子代理次段完成'}]}},
                {'timestamp': '2026-12-15T18:43:01.000Z', 'type': 'token_usage_record',
                 'payload': {'response_id': 'resp_sub_2', 'model': 'gpt-6.2-sol',
                             'usage': {'input_tokens': 5000, 'cached_input_tokens': 0, 'output_tokens': 500, 'total_tokens': 5500}}},
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        # 3) 跨线程复刻：从 tid_main 第一轮之后复刻出 fork_tid（即使父会话后来继续聊了第二、三轮，复刻点也严格截在第一轮字节边界）
        first_turn_cut = len(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in f1_trunk[:5]).encode('utf-8'))
        with open(os.path.join(d2, 'rollout-2026-12-15T03-00-00-%s.jsonl' % fork_tid), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                {'timestamp': '2026-12-15T19:00:00.000Z', 'type': 'session_meta',
                 'payload': {'id': fork_tid, 'cwd': 'C:\\work\\paginated', 'forked_from_id': tid_main,
                             'history_base': {'thread_id': tid_main, 'end_byte_offset': first_turn_cut}}},
                {'timestamp': '2026-12-15T19:01:00.000Z', 'type': 'response_item',
                 'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '复刻会话新提问'}]}},
                {'timestamp': '2026-12-15T19:02:00.000Z', 'type': 'response_item',
                 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '复刻会话新回答'}]}},
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        db = os.path.join(self.tmp.name, 'codex', 'state_5.sqlite')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE threads(id TEXT, title TEXT, name TEXT, archived INT, rollout_path TEXT)')
        con.execute('INSERT INTO threads VALUES(?,?,?,?,?)', (tid_main, '首问标题', '多段主会话', 0, f2_path))
        con.commit()
        con.close()

        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        self.assertEqual(sorted(by), sorted(['codex_' + tid_main, 'codex_' + fork_tid]))
        s_main, s_fork = by['codex_' + tid_main], by['codex_' + fork_tid]
        self.assertIs(s_fork.parent, s_main)

        # 主会话：合并 F1 + F2，保留前两轮完整历史 + F2 第三轮，F1 尾部折叠为 1 处旧分支，子代理去重计为 1 个
        self.assertEqual((len(s_main.files), len(s_main.agent_files), len(s_main.agent_ids)), (2, 2, 1))
        self.assertEqual((s_main.version, s_main.effort), ('0.177.5', 'max'))
        c_main = cat.content(s_main)
        self.assertEqual(self.texts(c_main['items'], 'user'),
                         ['第一轮首段提问 UniqueSegOne', '第二轮首段提问', '第三轮改写后新问法 UniqueSegTwo'])
        self.assertEqual(self.texts(c_main['items'], 'asst'),
                         ['第一轮首段回答', '第二轮首段回答', '第三轮新回答完成'])
        branches = [it for it in c_main['items'] if it['kind'] == 'branch']
        self.assertEqual(len(branches), 1)
        self.assertEqual(self.texts(branches[0]['items'], 'user'), ['被中断改写的第三轮旧问法 RewoundOldAsk'])
        # 用量：主会话 3 次 (resp_f1_1 + resp_f1_2 + resp_f2_1) + 子代理 2 次 (resp_sub_1 + resp_sub_2) = 5 次，零丢失
        self.assertEqual(c_main['usage']['n'], 5)
        info_main = cat.info(s_main)
        self.assertEqual([(f['current']) for f in info_main['files']], [False, True])
        self.assertEqual((info_main['agents'], len(info_main['subagents']), info_main['counts']['records']), (1, 1, 2))

        # 多段子代理：合并 2 段完整对话与 2 次用量，且同文纯中断重试不生成冗余旧分支
        ag_c = cat.agent_content(sub_tid)
        self.assertEqual(self.texts(ag_c['items'], 'user'), ['子代理首段任务', '子代理次段同文重试'])
        self.assertEqual(self.texts(ag_c['items'], 'asst'), ['子代理首段完成', '子代理次段完成'])
        self.assertEqual((ag_c['n_branch'], ag_c['usage']['n'], ag_c['nfiles']), (0, 2, 2))
        ag_info = cat.agent_info(sub_tid)
        self.assertEqual([f['current'] for f in ag_info['files']], [False, True])

        # 全文检索：首段与次段关键词均能命中主会话，且 fid 前置锚点在渲染出的 HTML 中精确存在
        page_html = render.session_page(s_main, c_main, render.ServerMode(cat.agents, cat.agent_labels), info=info_main)
        for kw in ('UniqueSegOne', 'UniqueSegTwo', 'RewoundOldAsk'):
            hits = cat.search(kw)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]['session'].id, s_main.id)
            self.assertIn('id="%s"' % hits[0]['hits'][0]['anchor'], page_html)
        # 标准三栏 Agent Workspace UI 契约：顶栏 .sub-pill、右栏 #insp（工作区/协作图/详情）、头部 .sub-strip 与首页 .badge.ag
        self.assertIn('class="sub-pill"', page_html)
        self.assertIn('id="insp" aria-label="会话工作区"', page_html)
        self.assertNotIn('id="nav-subs"', page_html)
        self.assertIn('class="sub-strip">', page_html)
        self.assertIn('class="badge ag"', self.app.index_html())

        # 增量追加到 F2（grown 快速路径）后与冷启动结果完全一致
        with open(f2_path, 'a', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps({'timestamp': '2026-12-15T18:50:00.000Z', 'type': 'response_item',
                                'payload': {'type': 'message', 'role': 'user',
                                            'content': [{'type': 'input_text', 'text': '第四轮流式追加'}]}}) + '\n')
        self.assertTrue(cat.refresh(force=True))
        s_after = {x.id: x for x in cat.sessions}['codex_' + tid_main]
        self.assertEqual(len(self.texts(cat.content(s_after)['items'], 'user')), 4)
        cold = Catalog(self.app.index)
        cold.refresh(force=True)
        self.assertEqual(self.texts(cold.content({x.id: x for x in cold.sessions}['codex_' + tid_main])['items'], 'user'),
                         self.texts(cat.content(s_after)['items'], 'user'))
        # 复刻会话包含父历史首轮与复刻点标记
        c_fork = cat.content(s_fork)
        self.assertTrue(any(it['kind'] == 'fork' for it in c_fork['items']))
        self.assertIn('复刻会话新提问', self.texts(c_fork['items'], 'user'))

    def test_codex_spawn_vs_peer_boyle_goodall_clean_prompt_plan_and_web(self):
        root_tid = '01a28000-0000-7000-8000-000000000001'
        boyle_tid = '01a28000-1111-7000-8000-000000000011'
        goodall_tid = '01a28000-2222-7000-8000-000000000022'
        jr_tid = '01a28000-3333-7000-8000-000000000033'
        codex_dir = os.path.join(self.tmp.name, 'codex')
        os.makedirs(codex_dir, exist_ok=True)
        db = os.path.join(codex_dir, 'state_5.sqlite')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE threads(id TEXT, title TEXT, name TEXT, archived INT, model TEXT)')
        con.execute('CREATE TABLE thread_spawn_edges(parent_thread_id TEXT, child_thread_id TEXT, status TEXT)')
        leaked_title = (
            '# Files mentioned by the user:\n\n- `src/app.py`\n\n## My request:\n清理标签并打磨多代理拓扑\n第二行'
        )
        con.execute('INSERT INTO threads VALUES(?,?,?,?,?)', (root_tid, leaked_title, '', 0, 'gpt-6.3-astra'))
        con.executemany('INSERT INTO thread_spawn_edges VALUES(?,?,?)', [
            (root_tid, boyle_tid, 'open'),
            (root_tid, goodall_tid, 'open'),
            (boyle_tid, jr_tid, 'open'),
        ])
        con.commit()
        con.close()

        prompt_with_files = (
            '<codex_internal_context source="desktop">internal-meta</codex_internal_context>\n'
            '# Files mentioned by the user:\n\n- `src/app.py`: entry\n\n'
            '## My request:\n请让 Boyle 与 Goodall 对等协作排查'
        )
        q_reply = (
            '<send_user_message_question_reply>'
            + json.dumps([
                {'questionItemId': 'q1', 'question': '是否启用并行模式？', 'answer': '启用'},
                {'questionItemId': 'q2', 'question': '目标模块', 'answer': ['索引器', '渲染器']},
            ], ensure_ascii=False)
            + '</send_user_message_question_reply>'
        )
        self.rollout([
            cx(0, 'session_meta', {'id': root_tid, 'cwd': 'C:\\work\\cxmesh'}),
            cx(1, 'turn_context', {'model': 'gpt-6.3-astra', 'effort': 'high'}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': prompt_with_files},
                {'type': 'input_text', 'text': '<image name="shot.png">'},
                {'type': 'input_text', 'text': '</image>'},
            ]}),
            # 无文本的纯密文 reasoning 与高频 item_completed 应被 skip_line_bytes 安全跳过
            cx(3, 'response_item', {'type': 'reasoning', 'summary': [], 'encrypted_content': 'A' * 4096}),
            cx(3, 'event_msg', {'type': 'item_completed', 'item': {'payload': 'B' * 4096}}),
            cx(4, 'response_item', {'type': 'function_call', 'name': 'update_plan', 'call_id': 'cp1',
                                    'arguments': json.dumps({'plan': [
                                        {'step': '派发 Boyle 与 Goodall', 'status': 'completed'},
                                        {'step': '汇总对等结论', 'status': 'in_progress'},
                                    ]})}),
            cx(4, 'response_item', {'type': 'function_call_output', 'call_id': 'cp1', 'output': 'Plan updated'}),
            cx(5, 'response_item', {'type': 'web_search_call', 'call_id': 'cw1',
                                    'action': {'type': 'search', 'query': 'sqlite wal bulk insert', 'url': 'https://sqlite.org/wal.html'}}),
            cx(5, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_b',
                                    'arguments': json.dumps({'task_name': '/root/models', 'message': '负责模型层'})}),
            cx(5, 'response_item', {'type': 'function_call_output', 'call_id': 'sp_b', 'output': boyle_tid}),
            cx(6, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_g',
                                    'arguments': json.dumps({'task_name': '/root/explore', 'message': '负责检索层'})}),
            cx(6, 'response_item', {'type': 'function_call_output', 'call_id': 'sp_g', 'output': goodall_tid}),
            cx(8, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': q_reply}]}),
            cx(9, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '全部完成'}]}),
        ], name=root_tid)

        # Boyle: 由 root 派生，自己真正派生下级 HookeJr，同时与同级 Goodall 互发 send_message / followup_task 并调用 wait_agent
        self.rollout([
            cx(5, 'session_meta', {'id': boyle_tid, 'cwd': 'C:\\work\\cxmesh', 'source': {'subagent': {'thread_spawn': {
                'parent_thread_id': root_tid, 'agent_path': '/root/models', 'agent_nickname': 'Boyle', 'agent_role': 'worker'}}}}),
            cx(6, 'turn_context', {'model': 'gpt-6.2-sol', 'effort': 'high'}),
            cx(6, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '负责模型层'}]}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_jr',
                                    'arguments': json.dumps({'task_name': '/root/models/jr', 'message': '跑回归验证'})}),
            cx(7, 'response_item', {'type': 'function_call_output', 'call_id': 'sp_jr', 'output': jr_tid}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'pm_1',
                                    'arguments': json.dumps({'target': '/root/explore', 'message': 'Goodall 请同步接口字段'})}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'followup_task', 'call_id': 'pm_2',
                                    'arguments': json.dumps({'target': '/root/explore', 'message': '确认字段类型'})}),
            cx(8, 'response_item', {'type': 'function_call', 'name': 'wait_agent', 'call_id': 'wt_1',
                                    'arguments': json.dumps({'target': '/root/explore', 'timeout_ms': 5000})}),
            cx(8, 'response_item', {'type': 'agent_message', 'author': '/root/explore', 'recipient': '/root/models',
                                    'content': [{'type': 'text', 'text': '接口字段已确认'}]}),
            cx(9, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'pm_root',
                                    'arguments': json.dumps({'target': '/root', 'message': '向主控汇报完毕'})}),
        ], name=boyle_tid)

        self.rollout([
            cx(6, 'session_meta', {'id': goodall_tid, 'cwd': 'C:\\work\\cxmesh', 'source': {'subagent': {'thread_spawn': {
                'parent_thread_id': root_tid, 'agent_path': '/root/explore', 'agent_nickname': 'Goodall', 'agent_role': 'explorer'}}}}),
            cx(7, 'response_item', {'type': 'agent_message', 'author': '/root/models', 'recipient': '/root/explore',
                                    'content': [{'type': 'text', 'text': 'Goodall 请同步接口字段'}]}),
            cx(8, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'gm_1',
                                    'arguments': json.dumps({'target': '/root/models', 'message': '接口字段已确认'})}),
        ], name=goodall_tid)

        self.rollout([
            cx(7, 'session_meta', {'id': jr_tid, 'cwd': 'C:\\work\\cxmesh', 'source': {'subagent': {'thread_spawn': {
                'parent_thread_id': boyle_tid, 'agent_path': '/root/models/jr', 'agent_nickname': 'HookeJr'}}}}),
            cx(8, 'response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '回归通过'}]}),
        ], name=jr_tid)

        cat = self.open()
        s = {x.id: x for x in cat.sessions}['codex_' + root_tid]
        c = cat.content(s)
        # 1) 标题与提问均彻底剥离 # Files mentioned by the user: 与 <codex_internal_context>，且问答回复结构化可读
        self.assertEqual(c['title'], '清理标签并打磨多代理拓扑')
        u_texts = self.texts(c['items'], 'user')
        self.assertEqual(u_texts[0], '请让 Boyle 与 Goodall 对等协作排查')
        self.assertIn('- 是否启用并行模式？ 启用', u_texts[1])
        self.assertIn('- 目标模块：索引器、渲染器', u_texts[1])
        self.assertTrue(all('codex_internal_context' not in t and 'Files mentioned by the user' not in t
                            and 'send_user_message_question_reply' not in t for t in u_texts))

        # 2) info.plan / web_sources / subagents 层级父指针
        info = cat.info(s)
        self.assertEqual(info['plan']['done'], 1)
        self.assertEqual(info['plan']['total'], 2)
        self.assertEqual([(w['kind'], w['domain']) for w in info['web_sources']], [('search', 'sqlite.org')])
        sub_parents = {row['id']: row.get('parent', '') for row in info['subagents']}
        self.assertEqual(sub_parents, {boyle_tid: '', goodall_tid: '', jr_tid: boyle_tid})

        # 3) Boyle 的 /api/agent：subagents 仅含真子代 HookeJr（绝不含 Goodall！），peers 含 Goodall（发 2 收 1 共 3）
        get = self.serve()
        ag_boyle = json.loads(get('/api/agent?id=' + boyle_tid)[1])
        self.assertEqual([x['id'] for x in ag_boyle['subagents']], [jr_tid])
        self.assertEqual([(p['id'], p['name'], p['sent'], p['recv'], p['total']) for p in ag_boyle['peers']],
                         [(goodall_tid, 'explore', 2, 1, 3)])
        ag_goodall = json.loads(get('/api/agent?id=' + goodall_tid)[1])
        self.assertEqual(ag_goodall['subagents'], [])
        self.assertEqual([(p['id'], p['name'], p['sent'], p['recv'], p['total']) for p in ag_goodall['peers']],
                         [(boyle_tid, 'models', 1, 2, 3)])

        # 4) /api/collab 与离线导出 #collab
        collab = json.loads(get('/api/collab?page=' + s.page)[1])
        spawn_edges = {(e['from'], e['to']) for e in collab['edges'] if e['kind'] == 'spawn'}
        self.assertEqual(spawn_edges, {('root', boyle_tid), ('root', goodall_tid), (boyle_tid, jr_tid)})
        peer_edges = {(e['from'], e['to']): e['count'] for e in collab['edges'] if e['kind'] == 'peer'}
        self.assertEqual(peer_edges[(boyle_tid, goodall_tid)], 2)
        self.assertEqual(peer_edges[(goodall_tid, boyle_tid)], 1)
        self.assertEqual(peer_edges[(boyle_tid, 'root')], 1)
        exp = export_html(cat, s)
        self.assertIn('<script type="application/json" id="collab">', exp)

    def test_codex_fernet_ciphertext_stripped_and_reconciled_with_receiver_plaintext(self):
        root_tid = '01a29000-0000-7000-8000-000000000001'
        alpha_tid = '01a29000-1111-7000-8000-000000000011'
        beta_tid = '01a29000-2222-7000-8000-000000000022'
        gamma_tid = '01a29000-3333-7000-8000-000000000033'
        fernet_spawn_a = 'gAAAAABp9xK7' + ('A1b2C3d4_-' * 12) + '=='
        fernet_spawn_b = 'gAAAAABp9xK8' + ('E5f6G7h8_-' * 12) + '=='
        fernet_spawn_g = 'gAAAAABp9xK9' + ('R7s8T9u0_-' * 12) + '=='
        fernet_peer_ab = 'gAAAAABp9xL2' + ('J9k0L1m2_-' * 12) + '=='
        fernet_peer_br = 'gAAAAABp9xL5' + ('U1v2W3x4_-' * 12) + '=='
        fernet_unrecv = 'gAAAAABp9xM9' + ('N3p4Q5r6_-' * 12) + '=='

        final_body = '最终汇报第一段：完成 desktop_2 渲染管线审计。\n\n最终汇报第二段：全部测试通过。'
        final_env = (
            'Message Type: FINAL_ANSWER\n'
            'Task name: /root/desktop_2\n'
            'Sender: /root/desktop_2\n'
            'Payload:\n' + final_body
        )
        empty_msg_env = (
            'Message Type: MESSAGE\n'
            'Task name: /root/desktop_2\n'
            'Sender: /root/models\n'
            'Payload:\n'
        )
        empty_task_env = (
            'Message Type: NEW_TASK\n'
            'Task name: /root/desktop_2\n'
            'Sender: /root\n'
            'Payload:\n'
        )

        self.rollout([
            cx(0, 'session_meta', {'id': root_tid, 'cwd': 'C:\\work\\cxcipher'}),
            cx(1, 'turn_context', {'model': 'gpt-6.3-astra', 'effort': 'high'}),
            cx(2, 'response_item', {'type': 'message', 'role': 'user',
                                    'content': [{'type': 'input_text', 'text': '测试加密子代理通信净化'}]}),
            cx(3, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_a',
                                    'arguments': json.dumps({'task_name': '/root/models', 'message': fernet_spawn_a})}),
            cx(3, 'response_item', {'type': 'function_call_output', 'call_id': 'sp_a', 'output': alpha_tid}),
            cx(4, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_b',
                                    'arguments': json.dumps({'task_name': '/root/desktop_2', 'message': fernet_spawn_b})}),
            cx(4, 'response_item', {'type': 'function_call_output', 'call_id': 'sp_b', 'output': beta_tid}),
            cx(4, 'response_item', {'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'sp_g',
                                    'arguments': json.dumps({'message': fernet_spawn_g})}),
            cx(4, 'response_item', {'type': 'function_call_output', 'call_id': 'sp_g', 'output': gamma_tid}),
            # 发送给 desktop_2 但接收方尚未落盘 agent_message 的孤立加密催办
            cx(8, 'response_item', {'type': 'function_call', 'name': 'followup_task', 'call_id': 'fu_b',
                                    'arguments': json.dumps({'target': '/root/desktop_2', 'message': fernet_unrecv})}),
            cx(8, 'response_item', {'type': 'function_call_output', 'call_id': 'fu_b', 'output': 'ok'}),
            # 接收来自 desktop_2 的加密 MESSAGE 信封 + 明文 FINAL_ANSWER 信封（同方向不得互相冲抵！）
            cx(8, 'response_item', {'type': 'agent_message', 'author': '/root/desktop_2', 'recipient': '/root',
                                    'content': [{'type': 'input_text', 'text': empty_msg_env},
                                                {'type': 'encrypted_content', 'encrypted_content': 'ENC_BLOB_1'}]}),
            cx(9, 'response_item', {'type': 'agent_message', 'author': '/root/desktop_2', 'recipient': '/root',
                                    'content': [{'type': 'input_text', 'text': final_env}]}),
            cx(10, 'response_item', {'type': 'message', 'role': 'assistant',
                                     'content': [{'type': 'output_text', 'text': '完成'}]}),
        ], name=root_tid)

        self.rollout([
            cx(3, 'session_meta', {'id': alpha_tid, 'cwd': 'C:\\work\\cxcipher', 'source': {'subagent': {'thread_spawn': {
                'parent_thread_id': root_tid, 'agent_path': '/root/models', 'agent_nickname': 'Boyle'}}}}),
            cx(4, 'response_item', {'type': 'message', 'role': 'user',
                                    'content': [{'type': 'input_text', 'text': 'Alpha 首问明文：审计存储引擎\n\n保持零回归'}]}),
            cx(5, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'sm_ab',
                                    'arguments': json.dumps({'target': '/root/desktop_2', 'message': fernet_peer_ab})}),
            cx(5, 'response_item', {'type': 'function_call_output', 'call_id': 'sm_ab', 'output': 'sent'}),
        ], name=alpha_tid)

        self.rollout([
            cx(4, 'session_meta', {'id': beta_tid, 'cwd': 'C:\\work\\cxcipher', 'source': {'subagent': {'thread_spawn': {
                'parent_thread_id': root_tid, 'agent_path': '/root/desktop_2', 'agent_nickname': 'Locke'}}}}),
            # 对应 spawn_agent 的初始加密 NEW_TASK 信封（不应额外生成重复 peer 边）
            cx(4, 'response_item', {'type': 'agent_message', 'author': '/root', 'recipient': '/root/desktop_2',
                                    'content': [{'type': 'input_text', 'text': empty_task_env},
                                                {'type': 'encrypted_content', 'encrypted_content': 'ENC_TASK_0'}]}),
            # 对应 models 发来的加密 MESSAGE 信封（与发送端 send_message 一对一合并为 1 条，绝不双计，且绝不泄露空 Payload: 信封头）
            cx(6, 'response_item', {'type': 'agent_message', 'author': '/root/models', 'recipient': '/root/desktop_2',
                                    'content': [{'type': 'input_text', 'text': empty_msg_env},
                                                {'type': 'encrypted_content', 'encrypted_content': 'ENC_MSG_1'}]}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'sm_br',
                                    'arguments': json.dumps({'target': '/root', 'message': fernet_peer_br})}),
            cx(7, 'response_item', {'type': 'function_call_output', 'call_id': 'sm_br', 'output': 'sent'}),
        ], name=beta_tid)

        # gamma (Huygens) 给 desktop_2 发 3 条消息，验证 desktop_2 的 peers 按 (-total, -sent, name) 降序排列（Huygens 3 条排在 models 1 条之前）
        self.rollout([
            cx(4, 'session_meta', {'id': gamma_tid, 'cwd': 'C:\\work\\cxcipher', 'source': {'subagent': {'thread_spawn': {
                'parent_thread_id': root_tid, 'agent_nickname': 'Huygens'}}}}),
            cx(5, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'gm_1',
                                    'arguments': json.dumps({'target': '/root/desktop_2', 'message': '同步一'})}),
            cx(6, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'gm_2',
                                    'arguments': json.dumps({'target': '/root/desktop_2', 'message': '同步二'})}),
            cx(7, 'response_item', {'type': 'function_call', 'name': 'send_message', 'call_id': 'gm_3',
                                    'arguments': json.dumps({'target': '/root/desktop_2', 'message': '同步三'})}),
            cx(8, 'response_item', {'type': 'message', 'role': 'assistant',
                                    'content': [{'type': 'output_text', 'text': '辅助完成'}]}),
        ], name=gamma_tid)

        cat = self.open()
        s = {x.id: x for x in cat.sessions}['codex_' + root_tid]
        c = cat.content(s)
        all_hints = [t['hint'] for it in c['items'] if it['kind'] == 'tools' for t in it['tools']]
        self.assertTrue(all('gAAAAA' not in h for h in all_hints), all_hints)
        self.assertEqual(all_hints, ['/root/models', '/root/desktop_2', '', '/root/desktop_2'])
        # 含工具检索绝不命中 Fernet 密文碎片
        self.assertEqual(cat.search('gAAAAABp9x', tools=True), [])

        # 自定义 agent_path 末段名优先于随机科学家昵称；无 agent_path 时回退昵称；首次轻量 info() 标记 collab_summary.approx=True
        cat._collab.clear()
        info = cat.info(s)
        self.assertTrue(info['collab_summary'].get('approx'))
        sub_names = {r['id']: r['name'] for r in info['subagents']}
        self.assertEqual(sub_names, {alpha_tid: 'models', beta_tid: 'desktop_2', gamma_tid: 'Huygens'})

        cb = cat.collab(s)
        # _collab 缓存就绪后再次调用 info() 则携带精确计数且无 approx 标记
        self.assertFalse(cat.info(s)['collab_summary'].get('approx', False))
        # 验证子代理 peers 按总往来量降序排列
        ag_beta_info = cat.agent_info(beta_tid)
        self.assertEqual([(p['name'], p['total']) for p in ag_beta_info['peers']], [('Huygens', 3), ('models', 1)])
        cb_dump = json.dumps(cb, ensure_ascii=False)
        self.assertNotIn('gAAAAA', cb_dump)
        self.assertNotIn('Message Type:', cb_dump)
        self.assertNotIn('Payload:', cb_dump)

        # FINAL_ANSWER 剥离 4 行信封头保留纯多段明文（enc 未设，msg_type='FINAL_ANSWER'）
        finals = [m for m in cb['messages'] if m.get('msg_type') == 'FINAL_ANSWER']
        self.assertEqual(len(finals), 1)
        self.assertEqual(finals[0]['text'], final_body)
        self.assertFalse(finals[0].get('enc', False))

        # MESSAGE / NEW_TASK 加密条携带 enc=True 与诚实说明，且与发送端密文一对一去重（models->desktop_2 为 1；desktop_2->root 为 1 加密 + 1 明文 = 2；root->desktop_2 为 1 followup）
        enc_msgs = [m for m in cb['messages'] if m.get('enc')]
        self.assertTrue(any(m.get('msg_type') == 'MESSAGE' and '代理消息正文' in m['text'] for m in enc_msgs))
        self.assertTrue(any(m.get('msg_type') == 'NEW_TASK' and '任务指派正文' in m['text'] for m in enc_msgs))
        msg_texts = [m['text'] for m in cb['messages']]
        self.assertIn('Alpha 首问明文：审计存储引擎\n\n保持零回归', msg_texts)

        peer_edges = {(e['from'], e['to']): e['count'] for e in cb['edges'] if e['kind'] == 'peer'}
        self.assertEqual(peer_edges[(alpha_tid, beta_tid)], 1)
        self.assertEqual(peer_edges[(beta_tid, 'root')], 2)
        self.assertEqual(peer_edges[('root', beta_tid)], 1)
        rendered = render.session_page(s, c, render.ServerMode(cat.agents, cat.agent_labels), info=info)
        self.assertNotIn('gAAAAA', rendered)
        self.assertNotIn('Payload:', rendered)
        # 连续 ≥2 条对等子代理通知聚合为单个 .note-group（服务模式惰性包裹，过程摘要计入“2 条代理通信”）
        self.assertIn('<details class="fold sys note-group"><summary><b>2 条子代理消息</b>', rendered)
        self.assertIn('desktop_2 ×2 · 含 1 条明文：最终汇报第一段', rendered)
        self.assertIn('2 条代理通信', rendered)
        self.assertIn('<template class="lazy-b"><div class="ng-list">', rendered)
        standalone_html = export_html(cat, s)
        self.assertIn('<details class="fold sys note-group">', standalone_html)
        self.assertIn('<div class="ng-list"><div class="ng-item enc">', standalone_html)
        self.assertNotIn('<template class="lazy-b"><div class="ng-list">', standalone_html)


class GeminiTest(StoreCase):
    def gwrite(self, cid, steps, flavor='antigravity', mode='w'):
        logs = os.path.join(self.tmp.name, 'gemini', flavor, 'brain', cid, '.system_generated', 'logs')
        os.makedirs(logs, exist_ok=True)
        with open(os.path.join(logs, 'transcript_full.jsonl'), mode, encoding='utf-8', newline='\n') as f:
            for r in steps:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def gdb(self, flavor, rows, fts_rows=()):
        db = os.path.join(self.tmp.name, 'gemini', flavor, 'conversation_summaries.db')
        os.makedirs(os.path.dirname(db), exist_ok=True)
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, '
                    'workspace_uris TEXT, project_id TEXT, status TEXT, source TEXT, agent_name TEXT, '
                    'parent_conversation_id TEXT, nesting_depth INT, killed INT)')
        con.executemany('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?,?,?,?,?)', rows)
        con.execute('CREATE TABLE conversations_fts(conversation_id TEXT, archived INT)')
        con.executemany('INSERT INTO conversations_fts VALUES(?,?)', fts_rows)
        con.commit()
        con.close()

    def build(self):
        ag_root = os.path.join(self.tmp.name, 'gemini', 'antigravity')
        pic_u = os.path.join(ag_root, 'brain', GID, 'user_pic.png')
        pic_t = os.path.join(ag_root, 'brain', GID, 'shot.png')
        os.makedirs(os.path.dirname(pic_u), exist_ok=True)
        for p in (pic_u, pic_t):
            with open(p, 'wb') as f:
                f.write(PNG)
        outside = os.path.join(self.tmp.name, 'outside.png')
        with open(outside, 'wb') as f:
            f.write(PNG)
        pic_u_uri = 'file:///' + pic_u.replace('\\', '/').lstrip('/')
        self.gwrite(GID, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(1),
             'content': '<USER_REQUEST>\n帮我把 Gemini 接入进来\n</USER_REQUEST>\n'
                        '<ADDITIONAL_METADATA>\nThe current local time is: 2026-11-23.\n</ADDITIONAL_METADATA>\n'
                        '<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from None to Gemini 3.8 Flash (High).\n</USER_SETTINGS_CHANGE>',
             'media': [{'mime_type': 'image/png', 'uri': pic_u_uri}, {'mime_type': 'image/png', 'uri': outside}]},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(2),
             'input_tokens': 1000, 'cache_read_tokens': 2000, 'output_tokens': 100,
             'thinking': '先看文件并调用子代理',
             'tool_calls': [
                 {'name': 'edit_file', 'args': {'Path': 'd:\\work\\gmproj\\app.py', 'Target': 'a', 'Replacement': 'b'}},
                 {'name': 'run_command', 'args': {'CommandLine': 'pytest -q', 'toolSummary': '运行测试'}},
                 {'name': 'invoke_subagent', 'args': {'Role': 'Code Researcher', 'TypeName': 'research', 'Prompt': '查一下'}}]},
            {'step_index': 2, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE', 'created_at': ts(3),
             'content': 'Created At: 2026-11-23T21:00:00+08:00\nCompleted At: 2026-11-23T21:00:01+08:00\nEdited app.py'},
            {'step_index': 3, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'ERROR', 'created_at': ts(4),
             'content': 'Created At: 2026-11-23T21:00:01+08:00\nCompleted At: 2026-11-23T21:00:02+08:00\n1 failed',
             'error': 'exit code 1', 'media': [{'mime_type': 'image/png', 'uri': pic_t}]},
            {'step_index': 4, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE', 'created_at': ts(5),
             'content': 'Created At: 2026-11-23T21:00:02+08:00\nCompleted At: 2026-11-23T21:00:03+08:00\nLaunched subagent conversationId: %s' % GSUB},
            {'step_index': 5, 'source': 'SYSTEM', 'type': 'SYSTEM_MESSAGE', 'status': 'DONE', 'created_at': ts(6),
             'content': 'The following is a <SYSTEM_MESSAGE>\n子代理已完成\n</SYSTEM_MESSAGE>'},
            {'step_index': 6, 'source': 'SYSTEM', 'type': 'CHECKPOINT', 'status': 'DONE', 'created_at': ts(7),
             'content': '压缩后的上下文摘要'},
            {'step_index': 7, 'source': 'SYSTEM', 'type': 'ERROR_MESSAGE', 'status': 'ERROR', 'created_at': ts(8),
             'error': '网络短暂抖动'},
            {'step_index': 8, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(9),
             'model': 'gemini-4-neon-xhigh', 'input_tokens': 500, 'cache_read_tokens': 10000, 'output_tokens': 200,
             'content': 'Gemini 已经接好了。'},
        ])
        self.gwrite(GSUB, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(5),
             'content': '<USER_REQUEST>\n子代理查一下配置\n</USER_REQUEST>'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(6),
             'model': 'gemini-4-hydrogen-tiered-high', 'input_tokens': 400, 'cache_read_tokens': 1000, 'output_tokens': 80,
             'content': '子代理发现关键线索'},
        ])
        self.gwrite(GCLI, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(10),
             'content': '<USER_REQUEST>\n命令行跑一次\n</USER_REQUEST>'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(11),
             'model': 'gemini-4-neon-high', 'input_tokens': 100, 'cache_read_tokens': 0, 'output_tokens': 20,
             'content': '命令行完成'},
        ], flavor='antigravity-cli')
        self.gdb('antigravity-cli', [
            (GID, '', '', '', '', '', '', '', '', 0, 0),
        ])
        self.gdb('antigravity', [
            (GID, '接入 Gemini 支持', '', json.dumps(['file:///d%3A/work/gmproj']), 'p-main', 'CASCADE_RUN_STATUS_IDLE', '', '', '', 0, 0),
            (GSUB, 'Subagent research', '', '', '', 'CASCADE_RUN_STATUS_IDLE', '', 'research', GID, 1, 0),
            (GCLI, 'CLI 归档会话', '', json.dumps(['file:///d%3A/work/cli']), 'default-cli-project', 'CASCADE_RUN_STATUS_IDLE',
             'CORTEX_TRAJECTORY_SOURCE_CLI', '', '', 0, 0),
        ], fts_rows=[(GID, 0), (GCLI, 1)])
        # 同时放一个 Claude 和一个 Codex 会话，验证三来源并存
        self.write('aaaa1111', [user('u1', None, 'Claude 这边接入', 1, 'aaaa1111')])
        d = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '01', '01')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'rollout-2026-01-01T00-00-00-%s.jsonl' % TID), 'w', encoding='utf-8', newline='\n') as f:
            for r in (cx(0, 'session_meta', {'id': TID, 'cwd': 'C:\\work\\cxproj'}),
                      cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Codex 这边接入'}]})):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        return self.open()

    def test_antigravity_transcripts_subagents_images_and_three_sources(self):
        cat = self.build()
        gms = {s.cli_ids[0]: s for s in cat.sessions if s.src == 'gemini'}
        self.assertEqual(sorted(gms), sorted([GID, GCLI]))              # 子代理不列作顶层会话
        s, cli_s = gms[GID], gms[GCLI]
        c = cat.content(s)
        self.assertEqual((s.proj, s.archived, s.origin, s.model, s.effort), ('gmproj', False, 'antigravity', 'gemini-4-neon', 'xhigh'))
        self.assertEqual((cli_s.proj, cli_s.archived, cli_s.origin), ('cli', True, 'antigravity-cli'))
        self.assertEqual(c['title'], '接入 Gemini 支持')
        self.assertEqual(c['first_prompt'], '帮我把 Gemini 接入进来')
        self.assertEqual([it['kind'] for it in c['items']], ['user', 'think', 'tools', 'note', 'compact', 'summary', 'notice', 'asst'])
        # 用户图片在 ~/.gemini 内允许读取，目录外的图片拒绝读取
        prompt = c['items'][0]
        self.assertEqual(load_image(self.app.index, prompt['imgs'][0]), (PNG, 'image/png'))
        self.assertIsNone(load_image(self.app.index, prompt['imgs'][1]))
        # 工具调用配对、修改过的文件、失败输出、截图与子代理链接
        ed, cmd, sub_call = c['items'][2]['tools']
        self.assertEqual((ed['name'], ed['hint']), ('edit_file', 'd:\\work\\gmproj\\app.py'))
        self.assertEqual(load_tool(self.app.index, self.app.sources, ed['use'], ed['res'])['result'], 'Edited app.py')
        self.assertEqual([p for p, _, _ in c['changed']], ['d:\\work\\gmproj\\app.py'])
        self.assertEqual((cmd['name'], cmd['hint'], cmd['error'], cmd['nimg']), ('run_command', '运行测试', True, 1))
        self.assertEqual(sub_call['agent'], GSUB)
        d = load_tool(self.app.index, self.app.sources, cmd['use'], cmd['res'])
        self.assertTrue(d['error'])
        self.assertIn('1 failed', d['result'])
        self.assertIn('exit code 1', d['result'])
        self.assertEqual(load_image(self.app.index, d['images'][0]), (PNG, 'image/png'))
        # 用量包含主会话两步（老版本由 USER_SETTINGS_CHANGE 补出的 3.8 Flash + 4 Neon）以及子代理的 4 Hydrogen
        u = c['usage']
        self.assertEqual((u['n'], u['input'], u['cache_read'], u['output']), (3, 1900, 13000, 380))
        expected = ((1000 * 1.5 + 2000 * 0.15 + 100 * 7.5)
                    + (500 * 3 + 10000 * 0.15 + 200 * 15)
                    + (400 * 1.5 + 1000 * 0.075 + 80 * 7.5)) / 1e6
        self.assertAlmostEqual(u['cost'], expected, places=7)
        self.assertEqual({m['name'] for m in u['models']}, {'Gemini 3.8 Flash', 'Gemini 4 Neon', 'Gemini 4 Hydrogen'})
        self.assertEqual({e['effort'] for e in u['efforts']}, {'high', 'xhigh'})
        # 详情、子代理页、独立导出、搜索与统计
        info = cat.info(s)
        self.assertEqual((info['resume'], info['link'], info['id']), ('agy --conversation ' + GID, None, None))
        self.assertEqual(info['subagents'], [{'id': GSUB, 'name': 'research', 'model': 'Gemini 4 Hydrogen', 'cost': 0.001275}])
        self.assertEqual(cat.search('子代理发现关键线索'), [])          # 子代理不混进主搜索
        self.assertEqual([g['session'].src for g in cat.search('接入', src='gemini')], ['gemini'])
        st = stats.compute(cat, src='gemini')
        self.assertEqual((st['sessions'], st['total']['n'], st['quota']), (2, 4, []))
        top_main = next(x for x in st['top'] if x['page'] == s.page)
        self.assertEqual(top_main['agents'], 1)
        page = render.session_page(s, c, render.ServerMode(cat.agents), info=info)
        self.assertIn('<b>Gemini</b>', page)
        self.assertIn('data-src="gemini"', page)
        self.assertIn('href="/agent/%s"' % GSUB, page)
        self.assertIn('Gemini', render.session_markdown(s, c))
        exported = export_html(cat, s, images=True)
        self.assertIn('data:image/png;base64,', exported)
        self.assertNotIn('/static/', exported)
        idx_html = self.app.index_html()
        self.assertIn('class="seg srcs s3"', idx_html)
        self.assertIn('data-s="gemini"', idx_html)
        self.assertIn('data-g="', idx_html)
        # HTTP 接口：子代理页、搜索与统计按 src=gemini 筛选
        get = self.serve()
        status, body, _ = get('/agent/' + GSUB)
        self.assertEqual(status, 200)
        self.assertIn('子代理发现关键线索', body.decode())
        self.assertIn('<b>Gemini</b>', body.decode())
        self.assertEqual(json.loads(get('/api/stats?src=gemini&days=0')[1])['total']['n'], 4)
        self.assertEqual(json.loads(get('/api/search?q=%E6%8E%A5%E5%85%A5&src=gemini')[1])['total'], 1)
        # 增量追加后刷新
        self.gwrite(GID, [{'step_index': 9, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
                           'created_at': ts(12), 'content': '<USER_REQUEST>\n再来一轮\n</USER_REQUEST>'}], mode='a')
        self.assertTrue(cat.refresh(force=True))
        self.assertEqual(self.texts(cat.content(cat.by_page[s.page])['items'], 'user'), ['帮我把 Gemini 接入进来', '再来一轮'])

    def test_uri_and_model_parsing(self):
        self.assertEqual(gemini.parse_model('gemini-4-neon-xhigh'), ('gemini-4-neon', 'xhigh'))
        self.assertEqual(gemini.parse_model('gemini-4-hydrogen-tiered-high'), ('gemini-4-hydrogen', 'high'))
        self.assertEqual(gemini.parse_model('gemini-4-argon-trial'), ('gemini-4-argon', ''))
        self.assertEqual(gemini.parse_model('gemini-4-argon-e'), ('gemini-4-argon', ''))
        self.assertEqual(gemini.parse_model('gemini-3.8-flash-n'), ('gemini-3.8-flash', ''))
        self.assertEqual(gemini.parse_model('gemini-3.8-flash-tiered'), ('gemini-3.8-flash', ''))
        self.assertEqual(gemini.parse_model('Gemini 3.8 Flash (High)'), ('gemini-3.8-flash', 'high'))
        self.assertEqual(gemini.parse_model('Claude Opus 5.5 (High)'), ('claude-opus-5-5', 'high'))
        self.assertEqual(gemini.parse_model('None'), ('', ''))
        p = gemini.uri_to_path('file:///d%3A/Github/Sessiontool')
        self.assertTrue(p.lower().replace('\\', '/').endswith('d:/github/sessiontool'))
        self.assertFalse(p.startswith('\\d:') or p.startswith('/d:'))

    def test_conv_db_gen_metadata_recovers_model_tokens_and_thinking(self):
        def varint(n):
            out = bytearray()
            while True:
                b = n & 0x7f
                n >>= 7
                out.append(b | (0x80 if n else 0))
                if not n:
                    return bytes(out)

        def f_varint(fn, n):
            return varint((fn << 3) | 0) + varint(n)

        def f_bytes(fn, data):
            if isinstance(data, str):
                data = data.encode('utf-8')
            return varint((fn << 3) | 2) + varint(len(data)) + data

        def gen_blob(steps, raw_model, label, inp, out_tok, cr, think):
            usage = f_varint(2, inp) + f_varint(3, out_tok) + f_varint(5, cr) + f_varint(9, think)
            inner = f_bytes(4, usage) + (f_bytes(19, raw_model) if raw_model else b'') + (f_bytes(21, label) if label else b'')
            packed = b''.join(varint(s) for s in steps)
            return f_bytes(1, inner) + f_bytes(2, packed)

        cid = '33333333-3333-4333-8333-333333333333'
        # transcript_full.jsonl 里既没有 model（步骤 1）也没有 token 字段（步骤 2）
        self.gwrite(cid, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(1),
             'content': '<USER_REQUEST>\n用 gen_metadata 补齐\n</USER_REQUEST>'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(2),
             'input_tokens': 1000, 'cache_read_tokens': 2000, 'output_tokens': 300, 'content': '第一步'},
            {'step_index': 2, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(3),
             'content': '第二步'},
            {'step_index': 3, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(4),
             'model': 'MODEL_PLACEHOLDER_M535', 'input_tokens': 400, 'cache_read_tokens': 1000, 'output_tokens': 80, 'content': '第三步'},
        ])
        cdb = os.path.join(self.tmp.name, 'gemini', 'antigravity', 'conversations', cid + '.db')
        os.makedirs(os.path.dirname(cdb), exist_ok=True)
        con = sqlite3.connect(cdb)
        con.execute('CREATE TABLE gen_metadata(idx INT PRIMARY KEY, data BLOB)')
        con.execute('INSERT INTO gen_metadata VALUES(0, ?)',
                    (gen_blob([1], 'gemini-3.8-flash-tiered', '', 1000, 300, 2000, 180),))
        con.execute('INSERT INTO gen_metadata VALUES(1, ?)',
                    (gen_blob([2], 'gemini-4-argon-trial', 'Gemini 4 Argon (High)', 500, 120, 4000, 90),))
        con.execute('INSERT INTO gen_metadata VALUES(2, ?)',
                    (gen_blob([3], 'MODEL_PLACEHOLDER_M535', 'Gemini 4 Neon (XHigh)', 400, 80, 1000, 30),))
        con.commit()
        con.close()
        self.assertEqual(gemini.parse_model('MODEL_PLACEHOLDER_M535'), ('', ''))
        cat = self.open()
        s = [x for x in cat.sessions if x.cli_ids[0] == cid][0]
        u = cat.content(s)['usage']
        self.assertEqual((u['n'], u['unpriced'], u['thinking']), (3, 0, 300))
        self.assertEqual({m['name'] for m in u['models']}, {'Gemini 3.8 Flash', 'Gemini 4 Argon', 'Gemini 4 Neon'})
        self.assertEqual({e['effort'] for e in u['efforts']}, {'default', 'high', 'xhigh'})
        self.assertEqual((s.model, s.effort), ('gemini-4-neon', 'xhigh'))

    def test_empty_stubs_skipped_and_unknown_projects_and_models_handled(self):
        # Claude 空占位文件（仅含 file-history-snapshot）和 Codex 仅含 session_meta 的空文件不生成空会话
        self.write('stub0001', [{'type': 'file-history-snapshot', 'messageId': 'x'}])
        d = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '01', '01')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'rollout-2026-01-01T00-00-00-%s.jsonl' % TID), 'w', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps(cx(0, 'session_meta', {'id': TID, 'cwd': 'C:\\work\\empty'})) + '\n')
        # Antigravity：一个无 workspace 但绑定 config/projects 自定义项目，一个完全无文件夹且含未记录模型的回复
        g_proj, g_free = '11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'
        self.gwrite(g_proj, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(1),
             'content': '<USER_REQUEST>\n带项目配置\n</USER_REQUEST>'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(2),
             'model': 'gemini-4-neon-xhigh', 'input_tokens': 100, 'cache_read_tokens': 0, 'output_tokens': 10, 'content': '好'},
        ])
        self.gwrite(g_free, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(3),
             'content': '<USER_REQUEST>\n没选文件夹的提问\n</USER_REQUEST>'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(4),
             'input_tokens': 100, 'cache_read_tokens': 0, 'output_tokens': 10, 'content': '回复'},
            {'step_index': 2, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(5),
             'model': 'brand-new-model-9', 'input_tokens': 50, 'cache_read_tokens': 0, 'output_tokens': 5, 'content': '新模型'},
        ])
        self.gdb('antigravity', [
            (g_proj, '项目内对话', '', '', 'proj-custom', 'CASCADE_RUN_STATUS_IDLE', '', '', '', 0, 0),
            (g_free, '随手一问', '', '', 'builtin-playground', 'CASCADE_RUN_STATUS_IDLE', '', '', '', 0, 0),
        ])
        pdir = os.path.join(self.tmp.name, 'gemini', 'config', 'projects')
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, 'proj-custom.json'), 'w', encoding='utf-8') as f:
            json.dump({'id': 'proj-custom', 'name': '我的自定义项目', 'projectResources': {}}, f, ensure_ascii=False)
        cat = self.open()
        self.assertEqual(len(cat.sessions), 2)
        by = {s.cli_ids[0]: s for s in cat.sessions}
        self.assertEqual(by[g_proj].proj, '我的自定义项目')
        self.assertEqual(by[g_free].proj, '无文件夹')
        st = stats.compute(cat, src='gemini')
        self.assertEqual(st['favorite']['name'], 'Gemini 4 Neon')       # 优先有名字的模型，且空模型不占彩色槽位
        by_m = {m['model']: m for m in st['models']}
        self.assertEqual(by_m['']['name'], '未记录模型')
        self.assertEqual(by_m['']['slot'], stats.SLOTS)
        self.assertEqual(st['total']['unpriced_models'], ['brand-new-model-9'])
        self.assertEqual(cat.content(by[g_free])['usage']['unpriced_models'], ['brand-new-model-9'])

    def test_stats_slots_are_scoped_per_source(self):
        # 其他来源占满 10 个高花费模型时，切到 Claude 视图后 Claude 自己的模型仍应各自获得独立槽位而非归入“其他”
        steps = []
        for i in range(12):
            steps.append({'step_index': i, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(i + 1),
                          'model': 'gemini-4-neon' if i == 0 else 'custom-big-model-%d' % i,
                          'input_tokens': 100000, 'cache_read_tokens': 0, 'output_tokens': 100000, 'content': 'ok'})
        self.gwrite(GID, [{'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
                           'created_at': ts(0), 'content': '<USER_REQUEST>\n高消耗\n</USER_REQUEST>'}] + steps)
        self.write('aaaa1111', [
            user('u1', None, '问一', 1, 'aaaa1111'),
            reply('a1', 'u1', 'm1', '答一', 2, 'aaaa1111', model='claude-opus-5-5', out=10),
            reply('a2', 'a1', 'm2', '答二', 3, 'aaaa1111', model='claude-fable-5-2', out=10),
            reply('a3', 'a2', 'm3', '答三', 4, 'aaaa1111', model='claude-haiku-5-5', out=10),
        ])
        cat = self.open()
        st = stats.compute(cat, src='claude')
        self.assertEqual(set(st['slots']), {'Opus 5.5', 'Fable 5.2', 'Haiku 5.5'})
        self.assertTrue(all(m['slot'] < len(st['slots']) for m in st['models']))

    def test_gemini_login_account_and_unified_formatting(self):
        # 1) 从 app_storage.json 读取登录邮箱，且与同邮箱 Claude 未登记会话不互相覆盖
        gdir = os.path.join(self.tmp.name, 'gemini')
        os.makedirs(gdir, exist_ok=True)
        with open(os.path.join(gdir, 'app_storage.json'), 'w', encoding='utf-8') as f:
            json.dump({'agy.onboarding.lastLoginUsername': 'shared@example.com'}, f)
        self.gwrite(GID, [{'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
                           'created_at': ts(1), 'content': '<USER_REQUEST>\n测试账号\n</USER_REQUEST>'}])
        self.write('aaaa1111', [
            {'type': 'attachment', 'uuid': 'att1', 'parentUuid': None, 'timestamp': ts(1), 'sessionId': 'aaaa1111',
             'attachment': {'type': 'session_context', 'context': {'userEmail': 'shared@example.com'}}},
            user('u1', 'att1', 'Claude 同邮箱测试', 2, 'aaaa1111'),
            asst('a1', 'u1', '好', 3, 'aaaa1111'),
        ])
        cat = self.open()
        by_src = {s.src: s for s in cat.sessions}
        self.assertEqual(by_src['gemini'].account, 'gemini:shared@example.com')
        self.assertEqual(cat.account(by_src['gemini'])['name'], 'shared')
        self.assertEqual(cat.account(by_src['gemini'])['id'], '')
        self.assertEqual(cat.account(by_src['claude'])['src'], 'claude')
        self.assertNotEqual(by_src['claude'].account, by_src['gemini'].account)
        idx_html = self.app.index_html()
        self.assertIn('data-acct="gemini:shared@example.com"', idx_html)
        self.assertIn('class="badge cl srcb">Claude</span>', idx_html)
        self.assertIn('class="badge gm srcb">Gemini</span>', idx_html)
        # 2) 无 app_storage.json 时回退到 antigravity-cli/cli.log
        os.remove(os.path.join(gdir, 'app_storage.json'))
        cli_log = os.path.join(gdir, 'antigravity-cli', 'cli.log')
        os.makedirs(os.path.dirname(cli_log), exist_ok=True)
        with open(cli_log, 'w', encoding='utf-8') as f:
            f.write('I1115 22:57:22 applyAuthResult: email=cliuser@example.com, authMethod=consumer\n')
        cat.refresh(force=True)
        gs = [s for s in cat.sessions if s.src == 'gemini'][0]
        self.assertEqual(gs.account, 'gemini:cliuser@example.com')
        self.assertEqual(cat.account(gs)['email'], 'cliuser@example.com')
        # 3) 金额小数位：>= $0.01 与 $0.00 统一千分位 + 两位小数，仅 (0, 0.01) 保留三位
        self.assertEqual(render.money(None), '—')
        self.assertEqual(render.money(0), '$0.00')
        self.assertEqual(render.money(0.004), '$0.004')
        self.assertEqual(render.money(1.5), '$1.50')
        self.assertEqual(render.money(858.82), '$858.82')
        self.assertEqual(render.money(1162.45), '$1,162.45')
        self.assertEqual(render.money(12345.6), '$12,345.60')

    def test_gemini_swarm_multi_workers_tools_ultra_and_trimming(self):
        w1 = 'dddd1111-1111-4111-8111-111111111111'
        w2 = 'dddd2222-2222-4222-8222-222222222222'
        w3 = 'dddd3333-3333-4333-8333-333333333333'
        w4 = 'dddd4444-4444-4444-8444-444444444444'
        self.assertEqual(gemini.parse_model('gemini-4-neon-ultra'), ('gemini-4-neon', 'ultra'))
        self.assertEqual(pricing.key('gemini-4-neon-ultra'), 'gemini-4-neon')
        self.gwrite(GID, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(1),
             'content': '', 'media': [{'mime_type': 'audio/mp4', 'uri': 'file:///tmp/a.m4a'}]},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(2),
             'model': 'gemini-4-neon-ultra', 'input_tokens': 100, 'cache_read_tokens': 0, 'output_tokens': 20,
             'tool_calls': [
                 {'name': 'swarm', 'args': {'action': 'add', 'name': 'worker', 'n': 2, 'brief': '并行处理'}},
                 {'name': 'read_board', 'args': {'since': 12, 'status': 'unread'}},
                 {'name': 'manage_task', 'args': {'Action': 'status', 'TaskId': 'conv/task-9'}},
                 {'name': 'swarm_wait', 'args': {'since': 12, 'mentions_only': True}},
                 {'name': 'post_message', 'args': {'text': '大家好'}},
                 {'name': 'schedule', 'args': {'DurationSeconds': 60, 'Prompt': '检查状态'}},
                 {'name': 'send_message', 'args': {'Recipient': w1, 'Message': '继续下一步'}},
                 {'name': 'generate_image', 'args': {'ImageName': 'hero', 'Prompt': '一只猫'}},
                 {'name': 'search_marketplace', 'args': {'queries': ['figma', 'design']}},
                 {'name': 'webview_browser', 'args': {'intention': '检查统计页面', 'script': 'click(1)'}},
                 {'name': 'finish', 'args': {'result': '全部检查通过'}},
                 {'name': 'read_board', 'args': {}},
                 {'name': 'run_workflow', 'args': {'Description': '并行巡检'}},
             ]},
            {'step_index': 2, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE', 'created_at': ts(3),
             'content': 'Spawned worker-1 (%s) and worker-2 (%s)' % (w1, w2)},
            *[{'step_index': 3 + k, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE', 'created_at': ts(3), 'content': 'ok'}
              for k in range(11)],
            {'step_index': 14, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE', 'created_at': ts(3),
             'content': 'Workflow agent %s finished' % w3},
            {'step_index': 15, 'source': 'SYSTEM', 'type': 'SYSTEM_MESSAGE', 'status': 'DONE', 'created_at': ts(4),
             'content': 'The following is a <SYSTEM_MESSAGE>\nWorkflow %s done\n' % w4 + ('超长系统通知' * 2000) + '\n</SYSTEM_MESSAGE>'},
        ])
        # worker-1 自己又拉起一个 helper w3，验证嵌套子代理互跳与带 ?from= 返回
        self.gwrite(w1, [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(3),
             'content': '<USER_REQUEST>\n子任务一\n</USER_REQUEST>'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(4),
             'model': 'gemini-4-hydrogen-high', 'input_tokens': 200, 'cache_read_tokens': 0, 'output_tokens': 40,
             'tool_calls': [{'name': 'swarm', 'args': {'action': 'add', 'name': 'helper', 'brief': '协助排查'}}]},
            {'step_index': 2, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE', 'created_at': ts(5),
             'content': 'Spawned helper (%s)' % w3},
        ])
        for wid in (w2, w3, w4):
            self.gwrite(wid, [
                {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': ts(5),
                 'content': '<USER_REQUEST>\n子任务\n</USER_REQUEST>'},
                {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': ts(6),
                 'model': 'gemini-3.8-flash', 'input_tokens': 100, 'cache_read_tokens': 0, 'output_tokens': 20, 'content': '完毕'},
            ])
        # w4 模拟 Antigravity run_workflow 子代理：主表 parent_conversation_id 为空、nesting_depth=0、agent_name='self'，
        # 仅在 raw_summary 的字段 17.6 记着 root_conversation_id=GID
        def _pb_bytes(fn, data):
            b = data.encode('utf-8') if isinstance(data, str) else data
            out = bytearray()
            tag = (fn << 3) | 2
            for n in (tag, len(b)):
                while True:
                    c = n & 0x7f
                    n >>= 7
                    out.append(c | (0x80 if n else 0))
                    if not n:
                        break
            return bytes(out) + b
        raw_w4 = _pb_bytes(17, _pb_bytes(6, GID))
        db = os.path.join(self.tmp.name, 'gemini', 'antigravity', 'conversation_summaries.db')
        os.makedirs(os.path.dirname(db), exist_ok=True)
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, '
                    'workspace_uris TEXT, project_id TEXT, status TEXT, source TEXT, agent_name TEXT, '
                    'parent_conversation_id TEXT, nesting_depth INT, killed INT, raw_summary BLOB)')
        con.executemany('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', [
            (GID, '多代理协作', '', '', '', 'CASCADE_RUN_STATUS_RUNNING', '', '', '', 0, 0, None),
            (w1, 'worker-1', '', '', '', 'CASCADE_RUN_STATUS_IDLE', '', 'worker-1', GID, 1, 0, None),
            (w2, 'worker-2', '', '', '', 'CASCADE_RUN_STATUS_IDLE', '', 'worker-2', GID, 1, 1, None),
            (w3, 'helper', '', '', '', 'CASCADE_RUN_STATUS_IDLE', '', 'helper', GID, 1, 1, None),
            (w4, '并行巡检子任务', '', '', '', 'CASCADE_RUN_STATUS_IDLE', '', 'self', '', 0, 0, raw_w4),
        ])
        con.execute('CREATE TABLE conversations_fts(conversation_id TEXT, archived INT)')
        con.commit()
        con.close()
        cat = self.open()
        # w4 不得泄露为独立顶层会话，必须归入 GID 子代理并保留真实标题
        self.assertEqual(len(cat.sessions), 1)
        s = cat.sessions[0]
        self.assertEqual(len(s.agent_files), 4)
        self.assertEqual(cat.agent_labels.get(w4), '并行巡检子任务')
        self.assertEqual((s.effort, s.status['status_category']), ('ultra', 'in_progress'))
        c = cat.content(s)
        self.assertEqual(c['items'][0]['text'], '（音频附件）')
        tools = c['items'][1]['tools']
        self.assertEqual(tools[0]['agents'], [w1, w2])
        # send_message 与 run_workflow 都能关联子代理
        self.assertEqual(tools[6]['agent'], w1)
        self.assertEqual(tools[12]['agent'], w3)
        hints = [(t['name'], t['hint']) for t in tools]
        self.assertIn(('read_board', 'unread · since 12'), hints)
        self.assertIn(('read_board', '读取全部'), hints)
        self.assertIn(('manage_task', 'status task-9'), hints)
        self.assertIn(('swarm_wait', 'since 12 · mentions'), hints)
        self.assertIn(('post_message', '大家好'), hints)
        self.assertIn(('schedule', '60s · 检查状态'), hints)
        self.assertIn(('send_message', w1[:8] + ': 继续下一步'), hints)
        self.assertIn(('generate_image', 'hero: 一只猫'), hints)
        self.assertIn(('search_marketplace', 'figma / design'), hints)
        self.assertIn(('webview_browser', '检查统计页面'), hints)
        self.assertIn(('finish', '全部检查通过'), hints)
        note = [it for it in c['items'] if it['kind'] == 'note'][0]
        self.assertLessEqual(len(note['text']), gemini.MAX_NOTE + 20)
        self.assertEqual(note['agents'], [w4])
        # 传 labels 时显示具体子代理名，不传时回退为“子代理 N →”
        page_plain = render.session_page(s, c, render.ServerMode(cat.agents), info=cat.info(s))
        self.assertIn('子代理 2 →', page_plain)
        page_named = render.session_page(s, c, render.ServerMode(cat.agents, cat.agent_labels), info=cat.info(s))
        self.assertIn('worker-1 →', page_named)
        self.assertIn('worker-2 →', page_named)
        self.assertIn('4 个子代理', page_named)
        self.assertIn('id="insp" aria-label="会话工作区"', page_named)
        self.assertNotIn('details class="nav-subs"', page_named)
        self.assertIn('class="sub-strip"', page_named)
        self.assertIn('data-agent="%s"' % w4, page_named)
        self.assertIn('并行巡检子任务 →', page_named)
        self.assertIn('4 个子代理', self.app.index_html())
        self.assertIn('class="badge ag"', self.app.index_html())
        # 子代理页与内嵌阅读抽屉接口 /api/agent：展示模型、用量、详情抽屉、已结束标记，以及嵌套子代理 ?from= 跳转与返回
        get = self.serve()
        st_api, b_api, _ = get('/api/agent?id=' + w1)
        self.assertEqual(st_api, 200)
        ag_json = json.loads(b_api)
        self.assertEqual((ag_json['id'], ag_json['model_name'], ag_json['effort']), (w1, 'Gemini 4 Hydrogen', 'high'))
        self.assertIn('子任务一', ag_json['html'])
        self.assertEqual([x['id'] for x in ag_json['subagents']], [w3])
        self.assertEqual(get('/api/agent?id=nope')[0], 404)
        st1, b1, _ = get('/agent/' + w1)
        self.assertEqual(st1, 200)
        h1 = b1.decode()
        self.assertIn('Gemini 4 Hydrogen · high', h1)
        self.assertIn('href="/agent/%s?from=%s"' % (w3, w1), h1)
        self.assertIn('<script type="application/json" id="info">', h1)
        st3, b3, _ = get('/agent/%s?from=%s' % (w3, w1))
        self.assertEqual(st3, 200)
        h3 = b3.decode()
        self.assertIn('回到子代理（worker-1）', h3)
        self.assertIn('<span class="badge">已结束</span>', h3)
        self.assertIn('Gemini 3.8 Flash', h3)

    def test_antigravity_native_swarm_files_board_threads_plan_and_web(self):
        sw_root = '99990000-0000-4000-8000-000000000001'
        c1_cid = '99990000-1111-4000-8000-000000000011'
        c2_cid = '99990000-2222-4000-8000-000000000022'
        hlp_cid = '99990000-3333-4000-8000-000000000033'

        self.gwrite(sw_root, [
            {'step_index': 0, 'type': 'USER_INPUT', 'created_at': ts(1),
             'content': '<USER_REQUEST>\n启动 Swarm 架构升级\n</USER_REQUEST>'},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': ts(2), 'model': 'gemini-4-neon-xhigh',
             'input_tokens': 500, 'cache_read_tokens': 0, 'output_tokens': 100,
             'tool_calls': [
                 {'name': 'update_steps', 'args': {'steps': [
                     {'title': '锁定契约', 'status': 'done'},
                     {'title': '并行施工', 'status': 'in_progress'},
                     {'title': '实机验收', 'status': 'pending'},
                 ]}},
                 {'name': 'search_web', 'args': {'query': 'svg dag layout bezier', 'domain': 'developer.mozilla.org'}},
                 {'name': 'read_url_content', 'args': {'Url': 'https://developer.mozilla.org/en-US/docs/Web/SVG/Tutorial/Paths'}},
             ]},
            *[{'step_index': 2 + k, 'type': 'GENERIC', 'created_at': ts(3), 'content': 'ok'} for k in range(3)],
        ])
        for wcid in (c1_cid, c2_cid, hlp_cid):
            self.gwrite(wcid, [
                {'step_index': 0, 'type': 'USER_INPUT', 'created_at': ts(3), 'content': '<USER_REQUEST>\n分片任务\n</USER_REQUEST>'},
                {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': ts(4), 'model': 'gemini-4-hydrogen-high',
                 'input_tokens': 200, 'cache_read_tokens': 0, 'output_tokens': 50, 'content': '分片完成'},
            ])

        sw_dir = os.path.join(self.tmp.name, 'gemini', 'antigravity', 'brain', sw_root, '.system_generated', 'swarm')
        os.makedirs(sw_dir, exist_ok=True)
        with open(os.path.join(sw_dir, 'swarm.json'), 'w', encoding='utf-8') as f:
            json.dump({'swarm_id': sw_root, 'backend': 'local', 'created_at': ts(1), 'version': 1}, f)
        with open(os.path.join(sw_dir, 'members.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'title': 'Sessiontool 三栏工作区共创',
                'members': {
                    'coordinator': {'conversation_id': sw_root, 'applied_model': 'Gemini 4 Neon (XHigh)',
                                    'phase': 'RUNNING', 'desired_state': 'RUNNING', 'killed': False,
                                    'role': 'coordinator', 'wake_mode': 'working'},
                    'carbon-1': {'conversation_id': c1_cid, 'applied_model': 'Gemini 4 Hydrogen (High)',
                                 'phase': 'RUNNING', 'desired_state': 'RUNNING', 'killed': False,
                                 'role': 'worker', 'wake_mode': 'mentions'},
                    'carbon-2': {'conversation_id': c2_cid, 'applied_model': 'Gemini 4 Hydrogen (High)',
                                 'phase': 'RUNNING', 'desired_state': 'RUNNING', 'killed': False,
                                 'role': 'worker', 'wake_mode': 'working'},
                    'verifier': {'conversation_id': hlp_cid, 'applied_model': 'Gemini 3.8 Flash',
                                 'phase': 'KILLED', 'desired_state': 'KILLED', 'killed': True,
                                 'role': 'worker', 'wake_mode': 'working'},
                },
            }, f, ensure_ascii=False)
        with open(os.path.join(sw_dir, 'plan.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'goal': {'title': '全量架构升级', 'line': '冷重建提速与三栏工作区'},
                'tasks': {'carbon-1': '后端引擎', 'carbon-2': '前端拓扑'},
                'threads': [{'id': 't-core', 'title': '核心改造线', 'goal': '零冲突并行交付', 'tasks': ['carbon-1', 'carbon-2']}],
            }, f, ensure_ascii=False)
        board_path = os.path.join(sw_dir, 'board.jsonl')
        with open(board_path, 'w', encoding='utf-8', newline='\n') as f:
            for row in (
                {'seq': 1, 'agent': 'coordinator', 'kind': 'brief', 'time': '2026-12-15 19:00:01', 'text': '@carbon-1 负责后端冷建引擎'},
                {'seq': 2, 'agent': 'coordinator', 'kind': 'brief', 'time': '2026-12-15 19:00:02', 'text': '@carbon-2 负责前端三栏视图'},
                {'seq': 3, 'agent': 'carbon-1', 'kind': 'brief', 'time': '2026-12-15 19:05:00', 'text': '@verifier 校验索引一致性'},
                {'seq': 4, 'agent': 'verifier', 'kind': '', 'time': '2026-12-15 19:06:00', 'text': '@carbon-1 [done] 校验全部一致'},
                {'seq': 5, 'agent': 'coordinator', 'kind': '', 'time': '2026-12-15 19:07:00', 'text': '@carbon 请同步最新契约'},
            ):
                f.write(json.dumps(row, ensure_ascii=False) + '\n')

        cat = self.open()
        # 即使没有 conversation_summaries.db，members.json 也能把全部 Swarm 成员归入主会话下而不泄露为顶层孤立会话
        self.assertEqual(len(cat.sessions), 1)
        s = cat.sessions[0]
        self.assertTrue(s.is_swarm)
        self.assertEqual(s.swarm_title, 'Sessiontool 三栏工作区共创')
        info = cat.info(s)
        self.assertTrue(info['collab_summary']['is_swarm'])
        self.assertFalse(info['collab_summary'].get('approx', False))
        self.assertEqual(info['collab_summary']['title'], 'Sessiontool 三栏工作区共创')
        idx_html = self.app.index_html()
        self.assertIn('class="badge ag swarm run"', idx_html)
        self.assertIn('Swarm · 3</span>', idx_html)
        self.assertEqual((info['plan']['done'], info['plan']['total']), (1, 3))
        self.assertEqual([(w['kind'], w['domain']) for w in info['web_sources']],
                         [('search', 'developer.mozilla.org'), ('fetch', 'developer.mozilla.org')])

        # 顶栏胶囊展示 Swarm 图标与标识
        page_html = render.session_page(s, cat.content(s), render.ServerMode(cat.agents, cat.agent_labels), info=info)
        self.assertIn('#i-swarm', page_html)
        self.assertIn('Swarm · 3', page_html)

        # /api/collab：verifier 由 carbon-1 通过 brief 派生（parent == 'carbon-1'），@carbon 前缀群组提及展开到 carbon-1 / carbon-2
        get = self.serve()
        collab = json.loads(get('/api/collab?page=' + s.page)[1])
        self.assertTrue(collab['is_swarm'])
        self.assertEqual(collab['goal']['title'], '全量架构升级')
        self.assertEqual(len(collab['threads']), 1)
        by_mid = {m['id']: m for m in collab['members']}
        self.assertEqual(by_mid['verifier']['parent'], 'carbon-1')
        self.assertEqual(by_mid['verifier']['state'], 'killed')
        self.assertEqual(by_mid['carbon-1']['state'], 'waiting')
        peer_edges = {(e['from'], e['to']): e['count'] for e in collab['edges'] if e['kind'] == 'peer'}
        self.assertEqual(peer_edges[('verifier', 'carbon-1')], 1)
        self.assertEqual(peer_edges[('coordinator', 'carbon-1')], 1)
        self.assertEqual(peer_edges[('coordinator', 'carbon-2')], 1)

        # carbon-1 的子代理抽屉：subagents 仅含 verifier，peers 含 verifier（收 1 条）
        ag_c1 = json.loads(get('/api/agent?id=' + c1_cid)[1])
        self.assertEqual([x['id'] for x in ag_c1['subagents']], [hlp_cid])
        self.assertEqual([(p['id'], p['name'], p['sent'], p['recv']) for p in ag_c1['peers']],
                         [(hlp_cid, 'verifier', 0, 1)])

        # board.jsonl 增量追加新消息时，会话 state 指纹自动更新以驱动实时 SSE
        sig_before = cat.state(s)
        with open(board_path, 'a', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps({'seq': 6, 'agent': 'carbon-1', 'kind': '', 'time': '2026-12-15 19:08:00',
                                'text': '@coordinator [done] 全部完工'}, ensure_ascii=False) + '\n')
        self.assertTrue(cat.refresh(force=True))
        s_new = cat.by_page[s.page]
        self.assertNotEqual(cat.state(s_new), sig_before)
        self.assertEqual(cat.collab(s_new)['messages'][-1]['seq'], 6)

        # 即使 conversation_summaries.db 中仍残留 CASCADE_RUN_STATUS_RUNNING，members.json 已标记 killed 的成员必须保持 killed
        db = os.path.join(self.tmp.name, 'gemini', 'antigravity', 'conversation_summaries.db')
        con = sqlite3.connect(db)
        try:
            con.execute('CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, '
                        'workspace_uris TEXT, project_id TEXT, status TEXT, source TEXT, agent_name TEXT, '
                        'parent_conversation_id TEXT, nesting_depth INT, killed INT, raw_summary BLOB)')
            con.executemany('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', [
                (sw_root, 'Swarm 主会话', '', '', '', 'CASCADE_RUN_STATUS_RUNNING', '', '', '', 0, 0, None),
                (hlp_cid, 'verifier', '', '', '', 'CASCADE_RUN_STATUS_RUNNING', '', 'verifier', sw_root, 1, 0, None),
            ])
            con.execute('CREATE TABLE conversations_fts(conversation_id TEXT, archived INT)')
            con.commit()
        finally:
            con.close()
        cat2 = self.open()
        s2 = cat2.by_page[s.page]
        by_mid2 = {m['id']: m for m in cat2.collab(s2)['members']}
        self.assertEqual(by_mid2['verifier']['state'], 'killed')
        sub_st = {a['id']: a.get('state') for a in cat2.info(s2)['subagents']}
        self.assertEqual(sub_st[hlp_cid], 'killed')


class UsageTest(StoreCase):
    def build(self):
        self.write('pppp0001', [user('p1', None, '原会话的问题', 1, 'pppp0001'),
                                reply('p2', 'p1', 'msg_p', '原会话的回答', 2, 'pppp0001', cw1h=0)])
        self.write('ffff0002', [user('p1', None, '原会话的问题', 1, 'pppp0001'),
                                reply('p2', 'p1', 'msg_p', '原会话的回答', 2, 'pppp0001', cw1h=0),
                                user('f1', 'p2', '复刻里的问题', 10, 'ffff0002'),
                                reply('f2', 'f1', 'msg_f', '复刻里的回答', 11, 'ffff0002', effort='high')])
        sub = os.path.join(self.proj, 'ffff0002', 'subagents')
        os.makedirs(sub)
        with open(os.path.join(sub, 'agent-x1.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (user('a1', None, '去查', 12, 'ffff0002', isSidechain=True),
                      reply('a2', 'a1', 'msg_a', '查到了', 13, 'ffff0002', model='claude-haiku-5-5', isSidechain=True)):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        self.session('local_parent', 'pppp0001')
        self.session('local_fork', 'ffff0002', forkedFromSessionId='local_parent')
        app_dir = os.path.dirname(self.store)
        with open(os.path.join(app_dir, 'plan-usage-history.json'), 'w', encoding='utf-8') as f:
            json.dump({'version': 2, 'samples': [{'t': 1, 'org': 'org-z', 'u': {'fh': 10, 'sd': 20}},
                                                 {'t': 2, 'org': 'org-z', 'u': {'fh': 30, 'sd': 40}},
                                                 {'t': 3, 'org': 'org-z', 'u': {'fh': None, 'sd': None}}]}, f)
        return self.open()

    def test_a_fork_pays_for_its_own_replies_and_its_subagents(self):
        cat = self.build()
        _, fork = self.content(cat, 'local_fork')
        _, parent = self.content(cat, 'local_parent')
        u = fork['usage']
        self.assertEqual((u['n'], parent['usage']['n']), (2, 1))      # 复刻点之前的那次回复算原会话的
        opus = (10 * 4 + 100 * 20 + 1000 * 0.2 + 500 * 8) / 1e6
        haiku = (10 * 0.1 + 100 * 0.5 + 1000 * 0.01 + 500 * 0.2) / 1e6
        self.assertAlmostEqual(u['cost'], opus + haiku, places=6)
        self.assertEqual({m['name']: m['n'] for m in u['models']}, {'Opus 5.5': 1, 'Haiku 5.5': 1})
        self.assertEqual({e['effort']: e['n'] for e in u['efforts']}, {'high': 1, 'max': 1})
        self.assertAlmostEqual(u['rate'], 2000 / (20 + 2000 + 1000))
        self.assertEqual(u['thinking'], 14)
        s = cat.by_page[[x for x in cat.sessions if x.id == 'local_fork'][0].page]
        page = render.session_page(s, fork, render.ServerMode(), info=cat.info(s))
        self.assertIn(render.money(u['cost']), page)

    def test_totals_count_each_reply_once(self):
        cat = self.build()
        d = stats.compute(cat)
        self.assertEqual(d['total']['n'], 3)
        self.assertEqual(sorted(m['name'] for m in d['models']), ['Haiku 5.5', 'Opus 5.5'])
        self.assertEqual(d['days'][0]['d'], '2026-01-01')
        self.assertEqual(sum(day['n'] for day in d['days']), 3)
        self.assertEqual(d['active_days'], 1)
        self.assertEqual(sum(map(sum, d['hours'])), 3)
        self.assertEqual(d['prompts'], 2)
        self.assertEqual([(q['org'], q['five_hour'], q['seven_day']) for q in d['quota']], [('org-z', 30, 40)])
        self.assertEqual(stats.compute(cat, src='codex')['total']['n'], 0)
        self.assertEqual(stats.compute(cat, days=7)['total']['n'], 0)       # 记录都在 2026-01-01


class PricingTest(StoreCase):
    def test_model_ids_and_tiers(self):
        self.assertEqual(pricing.key('claude-opus-4-1-20250805'), 'claude-opus-4-1')
        self.assertEqual(pricing.key('claude-opus-4-20250514'), 'claude-opus-4')
        self.assertEqual(pricing.key('claude-fable-5-2'), 'claude-fable-5-2')
        self.assertEqual(pricing.key('claude-mythos-5-2'), 'claude-mythos-5-2')
        self.assertEqual(pricing.key('claude-fable-5-1[1m]'), 'claude-fable-5-1')
        self.assertEqual(pricing.key('us.anthropic.claude-sonnet-4-5-20250929-v1:0'), 'claude-sonnet-4-5')
        self.assertEqual(pricing.key('gpt-5-codex'), 'gpt-5-codex')
        self.assertEqual(pricing.key('gpt-6-astra'), 'gpt-6-astra')
        self.assertEqual(pricing.key('gpt6astra'), 'gpt-6-astra')
        self.assertEqual(pricing.key('gpt-6.3-astra'), 'gpt-6.3-astra')
        self.assertEqual(pricing.key('gpt63astra'), 'gpt-6.3-astra')
        self.assertEqual(pricing.key('gpt-6.2-astra'), 'gpt-6.2-astra')
        self.assertEqual(pricing.key('gpt62astra'), 'gpt-6.2-astra')
        self.assertEqual(pricing.key('gpt-6.2-sol'), 'gpt-6.2-sol')
        self.assertEqual(pricing.key('gpt-6.1-terra'), 'gpt-6.1-terra')
        self.assertEqual(pricing.key('gpt-6-luna'), 'gpt-6-luna')
        self.assertEqual(pricing.key('gemini-3.6-flash'), 'gemini-3.6-flash')
        self.assertEqual(pricing.key('gpt-5.4'), 'gpt-5.4')
        self.assertEqual(pricing.key('gpt-5.3-codex'), 'gpt-5.3-codex')
        self.assertEqual(pricing.key('gpt-6-astra-2026-10-01'), 'gpt-6-astra')
        self.assertEqual(pricing.key('global.openai.gpt-6-astra'), 'gpt-6-astra')
        self.assertEqual(pricing.parts('claude-fable-5-2', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.8, 0.4, 0.02))
        self.assertEqual(pricing.parts('claude-fable-5-2', 'fast', 100000, 10000, 100000, 0, 0, 0)[:3], (1.6, 0.8, 0.04))
        self.assertEqual(pricing.parts('claude-sonnet-5-5', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.2, 0.1, 0.01))
        self.assertEqual(pricing.parts('gpt-6.3-astra', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.8, 0.4, 0.04))
        self.assertEqual(pricing.parts('gpt-6.3-astra', '', 200000, 10000, 100000, 0, 0, 0)[:3], (3.2, 0.6, 0.08))
        self.assertEqual(pricing.parts('gpt-6.3-astra', 'fast', 100000, 10000, 100000, 0, 0, 0)[:3], (1.6, 0.8, 0.08))
        self.assertEqual(pricing.parts('gpt-6.2-astra', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.8, 0.4, 0.04))
        self.assertEqual(pricing.parts('gpt-6.2-astra', '', 200000, 10000, 100000, 0, 0, 0)[:3], (3.2, 0.6, 0.08))
        self.assertEqual(pricing.parts('gpt-6.2-astra', 'fast', 100000, 10000, 100000, 0, 0, 0)[:3], (1.6, 0.8, 0.08))
        self.assertEqual(pricing.parts('gpt-6.2-sol', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.2, 0.1, 0.01))
        self.assertEqual(pricing.parts('gpt-6.1-terra', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.1, 0.05, 0.005))
        self.assertEqual(pricing.parts('gpt6astra', '', 100000, 10000, 100000, 0, 0, 0)[:3], (1.0, 0.5, 0.1))
        self.assertEqual(pricing.parts('gpt-6-astra', '', 200000, 10000, 100000, 0, 0, 0)[:3], (4.0, 0.75, 0.2))
        self.assertEqual(pricing.parts('gpt-6-astra', 'fast', 100000, 10000, 100000, 0, 0, 0)[:3], (2.0, 1.0, 0.2))
        self.assertIsNone(pricing.key('claude-opus-4-9'))
        self.assertEqual([pricing.model_name(m) for m in ('claude-fable-5-2', 'claude-opus-5-5', 'claude-3-5-haiku-20241022', 'claude-opus-4-20250514', 'gpt-6.1-sol',
                                                          'gemini-4-neon', 'gemini-4-hydrogen-tiered-high', 'gemini-3.8-flash', 'gemini-2.5-flash-lite')],
                         ['Fable 5.2', 'Opus 5.5', 'Haiku 3.5', 'Opus 4', 'GPT-6.1 Sol',
                          'Gemini 4 Neon', 'Gemini 4 Hydrogen', 'Gemini 3.8 Flash', 'Gemini 2.5 Flash-Lite'])
        self.assertEqual(pricing.key('gemini-4-neon-xhigh'), 'gemini-4-neon')
        self.assertEqual(pricing.key('gemini-4-hydrogen-tiered-high'), 'gemini-4-hydrogen')
        self.assertEqual(pricing.key('google.gemini-3.1-pro-preview'), 'gemini-3.1-pro')
        self.assertEqual(pricing.parts('gemini-4-neon', '', 100000, 10000, 100000, 0, 0, 0)[:3], (0.3, 0.15, 0.015))
        self.assertEqual(pricing.parts('gemini-3.1-pro', '', 150000, 10000, 100000, 0, 0, 0)[:3], (0.6, 0.18, 0.04))
        small = pricing.parts('claude-haiku-5-5', '', 1000, 0, 0, 0, 0, 0)
        big = pricing.parts('claude-haiku-5-5', '', 150000, 0, 0, 0, 0, 0)
        self.assertAlmostEqual(big[0] / 150, small[0] * 5)              # 提示词超过 10 万 token 换一档
        self.assertAlmostEqual(sum(pricing.parts('claude-opus-5-5', 'fast', 0, 1000, 0, 0, 0, 0)), 1000 * 40 / 1e6)
        self.assertEqual(pricing.parts('claude-opus-5-5', '', 0, 0, 0, 0, 0, 3)[4], 0.03)
        home = os.path.join(self.tmp.name, 'prices')
        os.makedirs(home)
        with open(os.path.join(home, 'prices.json'), 'w', encoding='utf-8') as f:
            json.dump({'my-model': [1, 2, 0.1], 'GPT-6.3-Astra': [3, 15, 0.3]}, f)
        try:
            pricing.configure(home)
            self.assertEqual(pricing.parts('my-model', '', 1e6, 1e6, 1e6, 1e6, 0, 0)[:4], (1, 2, 0.1, 1))
            # 用户在 prices.json 显式覆盖内置模型后，超过 272K 长提示词阈值也必须采用用户覆盖价，不被内置 TIERS 盖回
            self.assertEqual(pricing.parts('gpt-6.3-astra', '', 300000, 10000, 0, 0, 0, 0)[:2], (0.9, 0.15))
        finally:
            pricing.configure(os.path.join(self.tmp.name, 'none'))
        self.assertEqual(
            [pricing.model_name(m) for m in (
                'gpt-6.3-astra', 'gpt63astra', 'gpt-5.3-codex', 'gpt-5.1-codex-max',
                'gpt-5.4', 'codex-mini-latest', 'o4-mini-2025-04-16', 'o3')],
            ['GPT-6.3 Astra', 'GPT-6.3 Astra', 'GPT-5.3 Codex', 'GPT-5.1 Codex Max',
             'GPT-5.4', 'Codex Mini', 'o4-mini', 'o3'],
        )

    def test_codex_html_prompts_gemini_real_system_messages_and_subagent_stats_owner(self):
        from sessiontool import codex
        # 1) Codex 用户粘贴的 HTML / SVG / Vue template 绝不能被当作系统注入标签静默删除
        for user_markup in ('<div class="card">为什么布局错位？</div>',
                            '<svg viewBox="0 0 24 24"><path d="M0 0h10"/></svg>',
                            '<template><button>点我</button></template>'):
            self.assertFalse(codex.injected(user_markup))
        for sys_markup in ('<environment_context>\n<cwd>C:\\x</cwd>\n</environment_context>',
                           '<permissions instructions>\nallow\n</permissions instructions>',
                           '<collaboration_mode>auto</collaboration_mode>',
                           '<user_instructions>follow rules</user_instructions>'):
            self.assertTrue(codex.injected(sys_markup))

        d = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '02', '01')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'rollout-2026-02-01T00-00-00-%s.jsonl' % TID), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                cx(0, 'session_meta', {'id': TID, 'cwd': 'C:\\work\\htmlproj'}),
                cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [
                    {'type': 'input_text', 'text': '<environment_context><cwd>C:\\work</cwd></environment_context>'},
                    {'type': 'input_text', 'text': '<div class="hero">请修复这段组件样式</div>'},
                ]}),
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        # 2) Gemini 真实多段 <SYSTEM_MESSAGE> 套话剥离 + 提问正文中含嵌套字面量 <USER_REQUEST> 不截断
        real_sys = (
            'The following is a <SYSTEM_MESSAGE> not actually sent by the user. '
            'It is provided by the system as important information to pay attention to.\n\n'
            '<SYSTEM_MESSAGE>\n[swarm] new board message #1（含字面量 </SYSTEM_MESSAGE> 说明）\n</SYSTEM_MESSAGE>'
            'The following is a <SYSTEM_MESSAGE> not actually sent by the user. '
            'It is provided by the system as important information to pay attention to.\n\n'
            '<SYSTEM_MESSAGE>\n子代理回报：任务全部完成\n</SYSTEM_MESSAGE>'
        )
        nested_req = (
            '<USER_REQUEST>\n'
            '请检查 `<USER_REQUEST>内部示例</USER_REQUEST>` 是否会把后面的真实需求截断！\n'
            '</USER_REQUEST>\n'
            '<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>'
        )
        gdir = os.path.join(self.tmp.name, 'gemini', 'antigravity', 'brain', GID, '.system_generated', 'logs')
        os.makedirs(gdir, exist_ok=True)
        with open(os.path.join(gdir, 'transcript_full.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                {'step_index': 0, 'type': 'USER_INPUT', 'created_at': ts(1), 'content': nested_req},
                {'step_index': 1, 'type': 'SYSTEM_MESSAGE', 'created_at': ts(2), 'content': real_sys},
                {'step_index': 2, 'type': 'CHECKPOINT', 'created_at': ts(3), 'content': '检查点摘要正文'},
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        # 3) Claude 子代理若携带自身独立 sessionId（而非父 cli_id），统计页与会话页用量均须通过 agent_file_owner 完整归属
        self.write('p7770001', [user('u1', None, '主会话启动子代理', 1, 'p7770001')])
        sub = os.path.join(self.proj, 'p7770001', 'subagents')
        os.makedirs(sub, exist_ok=True)
        with open(os.path.join(sub, 'agent-indep1.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                user('su1', None, '独立 sid 子代理', 2, 'sub-own-sid-1', isSidechain=True),
                reply('sa1', 'su1', 'msg_indep_1', '子代理完成', 3, 'sub-own-sid-1', model='claude-haiku-5-5', isSidechain=True),
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        cat = self.open()
        cx_s = [x for x in cat.sessions if x.src == 'codex'][0]
        self.assertEqual(self.texts(cat.content(cx_s)['items'], 'user'), ['<div class="hero">请修复这段组件样式</div>'])

        gm_s = [x for x in cat.sessions if x.src == 'gemini'][0]
        gm_c = cat.content(gm_s)
        self.assertEqual(gm_c['first_prompt'], '请检查 `<USER_REQUEST>内部示例</USER_REQUEST>` 是否会把后面的真实需求截断！')
        note = [it for it in gm_c['items'] if it['kind'] == 'note'][0]
        self.assertNotIn('not actually sent by the user', note['text'])
        self.assertIn('[swarm] new board message #1（含字面量 </SYSTEM_MESSAGE> 说明）', note['text'])
        self.assertIn('子代理回报：任务全部完成', note['text'])
        # CHECKPOINT 同偏移产出的第 2 条 summary 记录拥有独立的 _1 锚点
        sum_it = [it for it in gm_c['items'] if it['kind'] == 'summary'][0]
        self.assertTrue(sum_it['u'].endswith('_1'))

        cl_s = [x for x in cat.sessions if x.src == 'claude'][0]
        cl_u = cat.content(cl_s)['usage']
        st_cl = stats.compute(cat, src='claude', days=0)
        self.assertEqual(cl_u['n'], 1)
        self.assertEqual(st_cl['total']['n'], 1)
        self.assertAlmostEqual(st_cl['total']['cost'], cl_u['cost'], places=8)

    def test_codex_and_gemini_native_tool_diffs_and_export(self):
        # 验证 Codex apply_patch（含新增/修改/删除/重命名）+ 内联 js apply_patch 转义解码，
        # 以及 Gemini edit_file / replace_file_content / multi_replace_file_content / write_file 的结构化 diffs
        patch_txt = '\n'.join([
            '*** Begin Patch',
            '*** Update File: src/old.py',
            '*** Move to: src/renamed.py',
            '@@ -10,2 +10,2 @@',
            ' keep',
            '-before',
            '+after',
            '*** Add File: src/added.py',
            '+hello',
            '*** Delete File: src/gone.py',
            '-bye',
            '*** End Patch',
        ])
        js_inline = "await tools.apply_patch('*** Begin Patch\\n*** Update File: src/js_mod.py\\n@@\\n-old_js\\n+new_js\\n*** End Patch');"
        d_cx = os.path.join(self.tmp.name, 'codex', 'sessions', '2026', '03', '01')
        os.makedirs(d_cx, exist_ok=True)
        with open(os.path.join(d_cx, 'rollout-2026-03-01T00-00-00-%s.jsonl' % TID), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                cx(0, 'session_meta', {'id': TID, 'cwd': 'C:\\work\\cxdiff'}),
                cx(1, 'response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '补丁测试'}]}),
                cx(2, 'response_item', {'type': 'custom_tool_call', 'name': 'apply_patch', 'call_id': 'p1', 'input': patch_txt}),
                cx(3, 'response_item', {'type': 'custom_tool_call_output', 'call_id': 'p1', 'output': 'Success'}),
                cx(4, 'response_item', {'type': 'function_call', 'name': 'js', 'call_id': 'p2',
                                        'arguments': json.dumps({'code': js_inline})}),
                cx(5, 'response_item', {'type': 'function_call_output', 'call_id': 'p2', 'output': 'Done'}),
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        gdir = os.path.join(self.tmp.name, 'gemini', 'antigravity', 'brain', GID, '.system_generated', 'logs')
        os.makedirs(gdir, exist_ok=True)
        with open(os.path.join(gdir, 'transcript_full.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                {'step_index': 0, 'type': 'USER_INPUT', 'created_at': ts(1),
                 'content': '<USER_REQUEST>\nGemini 编辑测试\n</USER_REQUEST>'},
                {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': ts(2), 'tool_calls': [
                    {'name': 'edit_file', 'args': {'Path': 'g/a.py', 'Edits': [
                        {'Target': 'foo = 1', 'Replacement': 'foo = 2'},
                        {'Target': 'bar = 3', 'Replacement': 'bar = 4'}]}},
                    {'name': 'replace_file_content', 'args': {
                        'TargetFile': 'g/b.py', 'StartLine': 42, 'TargetContent': 'old_line', 'ReplacementContent': 'new_line'}},
                    {'name': 'multi_replace_file_content', 'args': {
                        'TargetFile': 'g/c.py', 'ReplacementChunks': [
                            {'StartLine': 5, 'TargetContent': 'c1', 'ReplacementContent': 'c2'}]}},
                    {'name': 'write_file', 'args': {'Path': 'g/d.py', 'Content': 'x = 9\n'}},
                ]},
                *[{'step_index': 2 + k, 'type': 'GENERIC', 'created_at': ts(3), 'content': 'ok'} for k in range(4)],
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

        cat = self.open()
        cx_s = [x for x in cat.sessions if x.src == 'codex'][0]
        cx_tools = [t for it in cat.content(cx_s)['items'] if it['kind'] == 'tools' for t in it['tools']]
        d_ap = load_tool(self.app.index, self.app.sources, cx_tools[0]['use'], cx_tools[0]['res'])
        self.assertEqual(d_ap['diff_keys'], ['input'])
        self.assertEqual([(df['path'], df['op'], df['added'], df['removed']) for df in d_ap['diffs']], [
            ('src/old.py → src/renamed.py', 'update', 1, 1),
            ('src/added.py', 'add', 1, 0),
            ('src/gone.py', 'delete', 0, 1),
        ])
        d_js = load_tool(self.app.index, self.app.sources, cx_tools[1]['use'], cx_tools[1]['res'])
        self.assertEqual(d_js['diff_keys'], ['code'])
        self.assertEqual((d_js['diffs'][0]['path'], d_js['diffs'][0]['added'], d_js['diffs'][0]['removed']),
                         ('src/js_mod.py', 1, 1))
        # 无数值 hunk 头的 apply_patch 不伪造行号，导出使用 .diff.no-ln；新增/删除保留真实行号
        self.assertTrue(all(ln[2] == '' and ln[3] == '' for ln in d_js['diffs'][0]['lines']))
        self.assertEqual(d_ap['diffs'][1]['lines'][0][3], 1)
        self.assertIn('class="diff no-ln"', export_html(cat, cx_s))

        gm_s = [x for x in cat.sessions if x.src == 'gemini'][0]
        gm_tools = [t for it in cat.content(gm_s)['items'] if it['kind'] == 'tools' for t in it['tools']]
        gm_loaded = [load_tool(self.app.index, self.app.sources, t['use'], t['res']) for t in gm_tools]
        self.assertEqual((gm_loaded[0]['diffs'][0]['path'], gm_loaded[0]['diffs'][0]['added']), ('g/a.py', 2))
        self.assertEqual(gm_loaded[0]['diff_keys'], ['Path', 'Edits'])
        # StartLine=42 使删除/新增行号从 42 起算
        lines_b = [ln for ln in gm_loaded[1]['diffs'][0]['lines'] if ln[0] in ('-', '+')]
        self.assertEqual((lines_b[0][2], lines_b[1][3]), (42, 42))
        self.assertEqual(gm_loaded[2]['diffs'][0]['path'], 'g/c.py')
        self.assertEqual((gm_loaded[3]['diffs'][0]['path'], gm_loaded[3]['diffs'][0]['op']), ('g/d.py', 'add'))
        gm_html = export_html(cat, gm_s)
        self.assertIn('g/a.py', gm_html)
        self.assertIn('class="diff"', gm_html)


class LiveTest(StoreCase):
    def test_blocks_endpoint_sends_only_what_changed(self):
        self.write('aaaa1111', [user('u1', None, '第一轮', 1, 'aaaa1111'), asst('a1', 'u1', '答一', 2, 'aaaa1111'),
                                user('u2', 'a1', '第二轮', 3, 'aaaa1111'), asst('a2', 'u2', '答二', 4, 'aaaa1111')])
        cat = self.open()
        s = cat.sessions[0]
        get = self.serve()
        port = self.port

        def post(keys):
            import http.client
            con = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            con.request('POST', '/api/blocks', json.dumps({'page': s.page, 'keys': keys}),
                        {'Host': '127.0.0.1:%d' % port, 'Content-Type': 'application/json'})
            r = con.getresponse()
            body = json.loads(r.read())
            con.close()
            return body

        first = post([])
        self.assertEqual((first['start'], first['count'], len(first['blocks'])), (0, 3, 3))
        keys = [b.split('data-k="')[1][:8] for b in first['blocks']]
        self.assertEqual(post(keys)['blocks'], [])
        self.write('aaaa1111', [user('u3', 'a2', '第三轮', 5, 'aaaa1111')], mode='a')
        cat.refresh(force=True)
        later = post(keys)
        self.assertEqual((later['start'], later['count'], len(later['blocks'])), (3, 4, 1))
        self.assertIn('第三轮', later['blocks'][0])
        s = cat.by_page[s.page]                     # 同步以后会话对象是新建的
        self.assertEqual(later['sig'], cat.state(s))
        self.assertIn('第三轮', later['toc'])
        # 事件流一连上就报当前的指纹
        sock = socket.create_connection(('127.0.0.1', port), timeout=10)
        sock.sendall(('GET /api/live?page=%s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n' % (s.page, port)).encode())
        data = b''
        while b'\n\n' not in data.split(b'\r\n\r\n', 1)[-1]:
            data += sock.recv(4096)
        sock.close()
        self.assertIn(b'text/event-stream', data)
        self.assertIn(('event: hello\ndata: {"sig": "%s"}' % cat.state(s)).encode(), data)
        self.assertEqual(get('/stats')[0], 200)
        d = json.loads(get('/api/stats?days=0')[1])
        self.assertEqual((d['prompts'], d['range']['from']), (3, '2026-01-01'))
        self.assertEqual(get('/api/live?page=nope')[0], 404)
