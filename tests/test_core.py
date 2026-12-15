"""用临时目录里的合成记录验证：增量索引、合并、复刻、改写分支、搜索、按需取内容、HTTP 服务。"""
import base64
import http.client
import json
import os
import re
import tempfile
import threading
import unittest

from sessiontool import providers, render
from sessiontool.details import load_image, load_sent_image, load_tool
from sessiontool.export import export_html, export_markdown
from sessiontool.server import App, make_server
from sessiontool.sources import Sources

PNG = b'\x89PNG\r\n\x1a\nfake-image-bytes'


def ts(n):
    return '2026-01-01T00:%02d:%02d.000Z' % divmod(n, 60)


def user(uuid, parent, content, n, sid, **extra):
    d = {'type': 'user', 'uuid': uuid, 'parentUuid': parent, 'timestamp': ts(n), 'sessionId': sid, 'cwd': 'C:\\work\\proj',
         'message': {'role': 'user', 'content': content}}
    d.update(extra)
    return d


def asst(uuid, parent, content, n, sid, **extra):
    if isinstance(content, str):
        content = [{'type': 'text', 'text': content}]
    d = {'type': 'assistant', 'uuid': uuid, 'parentUuid': parent, 'timestamp': ts(n), 'sessionId': sid,
         'message': {'role': 'assistant', 'content': content}}
    d.update(extra)
    return d


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = os.path.join(self.tmp.name, 'projects')
        self.store = os.path.join(self.tmp.name, 'store')
        self.proj = os.path.join(self.root, 'C--work-proj')
        os.makedirs(self.proj)
        os.makedirs(self.store)
        self.app = None

    def tearDown(self):
        if self.app:
            self.app.index.close_all()
        self.tmp.cleanup()

    def write(self, cli, records, mode='w'):
        with open(os.path.join(self.proj, cli + '.jsonl'), mode, encoding='utf-8', newline='\n') as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def session(self, sid, cli, prior=(), **extra):
        d = {'sessionId': sid, 'cliSessionId': cli, 'priorCliSessionIds': list(prior), 'title': sid, 'cwd': 'C:\\work\\proj',
             'createdAt': len(os.listdir(self.store))}
        d.update(extra)
        with open(os.path.join(self.store, sid + '.json'), 'w', encoding='utf-8') as f:
            json.dump(d, f)

    def open(self):
        if self.app:
            self.app.index.close()
        self.app = App(Sources(root=self.root, stores=[self.store], home=os.path.join(self.tmp.name, 'home'),
                               codex=os.path.join(self.tmp.name, 'codex'), gemini=os.path.join(self.tmp.name, 'gemini'),
                               profile=os.path.join(self.tmp.name, 'claude.json')))
        self.app.catalog.refresh(force=True)
        return self.app.catalog

    def content(self, cat, sid):
        s = [x for x in cat.sessions if x.id == sid][0]
        return s, cat.content(s)

    def serve(self):
        """启动一个只在测试里用的服务，返回 get(path) → (状态码, 正文, 响应)。"""
        httpd = make_server(self.app, 0)
        port = self.port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def get(path, host=None):
            con = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            con.request('GET', path, headers={'Host': host or '127.0.0.1:%d' % port})
            r = con.getresponse()
            body = r.read()
            con.close()
            return r.status, body, r
        return get

    @staticmethod
    def texts(items, kind):
        return [it['text'] for it in items if it['kind'] == kind]


class IndexTest(Case):
    def test_incremental_sync_reads_only_new_complete_lines(self):
        self.write('aaaa1111', [user('u1', None, '第一条', 1, 'aaaa1111'), asst('a1', 'u1', '回复一', 2, 'aaaa1111')])
        cat = self.open()
        idx = self.app.index
        fid = idx.files()[0]['id']
        self.assertEqual(len(idx.rows(fid)), 2)
        path = os.path.join(self.proj, 'aaaa1111.jsonl')
        half = json.dumps(user('u3', 'u2', '写到一半', 4, 'aaaa1111'), ensure_ascii=False)
        with open(path, 'a', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps(user('u2', 'a1', '第二条', 3, 'aaaa1111'), ensure_ascii=False) + '\n' + half[:30])
        self.assertEqual(idx.sync(), 1)
        self.assertEqual([r['uuid'] for r in idx.rows(fid)], ['u1', 'a1', 'u2'])
        with open(path, 'a', encoding='utf-8', newline='\n') as f:
            f.write(half[30:] + '\n')
        idx.sync()
        self.assertEqual([r['uuid'] for r in idx.rows(fid)], ['u1', 'a1', 'u2', 'u3'])
        self.assertEqual(idx.sync(), 0)

    def test_rewritten_file_is_reparsed_from_scratch(self):
        self.write('aaaa1111', [user('u1', None, '旧内容旧内容旧内容', 1, 'aaaa1111')])
        self.open()
        idx = self.app.index
        self.write('aaaa1111', [user('x1', None, '完全不同的新内容，而且更长一些', 1, 'aaaa1111'), asst('x2', 'x1', '好', 2, 'aaaa1111')])
        idx.sync()
        self.assertEqual([r['uuid'] for r in idx.rows(idx.files()[0]['id'])], ['x1', 'x2'])


class MergeTest(Case):
    def test_prior_and_current_files_merge_into_one_session(self):
        self.write('aaaa1111', [user('u1', None, '你好', 1, 'aaaa1111'), asst('a1', 'u1', '在', 2, 'aaaa1111'),
                                user('u2', 'a1', '问题', 3, 'aaaa1111'),
                                user('s1', 'u2', '[Request interrupted by user]', 4, 'aaaa1111')])
        # 重启后的新文件带着旧消息的副本（uuid 不变），并把被中断的那条原样重发了一遍
        self.write('bbbb2222', [user('u1', None, '你好', 1, 'bbbb2222'), asst('a1', 'u1', '在', 2, 'bbbb2222'),
                                user('u2b', 'a1', '问题', 5, 'bbbb2222'), asst('a2', 'u2b', '答案', 6, 'bbbb2222')])
        self.session('local_s1', 'bbbb2222', prior=['aaaa1111'])
        cat = self.open()
        self.assertEqual(len(cat.sessions), 1)
        s, c = self.content(cat, 'local_s1')
        self.assertEqual(self.texts(c['items'], 'user'), ['你好', '问题'])
        self.assertEqual(self.texts(c['items'], 'asst'), ['在', '答案'])
        self.assertEqual((c['nfiles'], c['n_user']), (2, 2))

    def test_unlisted_transcript_becomes_its_own_session(self):
        self.write('cccc3333', [user('u1', None, '终端里的会话', 1, 'cccc3333', entrypoint='cli', version='2.1.312')])
        self.write('dddd4444', [user('u2', None, '桌面应用删掉清单的会话', 2, 'dddd4444', entrypoint='claude-desktop')])
        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        cli_s, desk_s = by['file_cccc3333'], by['file_dddd4444']
        self.assertTrue(cli_s.unlisted)
        self.assertFalse(cli_s.orphan)
        self.assertEqual((cli_s.origin, cli_s.version), ('cli', '2.1.312'))
        self.assertEqual(cat.content(cli_s)['title'], '终端里的会话')
        info = cat.info(cli_s)
        self.assertEqual((info['id'], info['link'], info['cli'], info['orphan']), (None, None, 'cccc3333', False))
        self.assertTrue(desk_s.orphan)
        html = self.app.index_html()
        self.assertEqual(html.count('不在应用列表中'), 1)
        self.assertIn('data-copy="cccc3333"', html)

    def test_cli_background_job_deletion_marks_session_archived(self):
        job_dir = os.path.join(self.tmp.name, 'jobs', 'job-1')
        os.makedirs(job_dir)
        state_file = os.path.join(job_dir, 'state.json')
        with open(state_file, 'w', encoding='utf-8') as f:
            json.dump({'jobId': 'job-1', 'sessionId': 'b1111111', 'name': 'project overview handoff review (2)',
                       'state': 'completed'}, f)
        self.write('b1111111', [user('u1', None, '后台任务提问', 1, 'b1111111', entrypoint='cli', sessionKind='bg')])
        self.write('s2222222', [user('u1', None, '隐藏历史提问', 2, 's2222222', entrypoint='cli'),
                                {'type': 'history-suppression', 'sessionId': 's2222222'}])
        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        self.assertFalse(by['file_b1111111'].archived)
        self.assertEqual(cat.content(by['file_b1111111'])['title'], 'project overview handoff review (2)')
        self.assertTrue(by['file_s2222222'].archived)
        sig_before = cat.state()
        # 模拟在 claude agents 里按 Ctrl+X 删除该后台任务：state.json 被删掉，.jsonl 保留在磁盘上
        os.remove(state_file)
        self.assertTrue(cat.refresh(force=True))
        self.assertNotEqual(cat.state(), sig_before)
        by = {s.id: s for s in cat.sessions}
        self.assertTrue(by['file_b1111111'].archived)
        self.assertIn('已归档', self.app.index_html())

    def test_claude_code_titles_and_slash_commands(self):
        slash = '<command-message>model</command-message>\n<command-name>/model</command-name>\n<command-args></command-args>'
        # 第一条是 /model，没有标题记录时跳过斜杠命令，取真正的第一条提问当标题
        self.write('m1111111', [
            user('u1', None, slash, 1, 'm1111111', entrypoint='cli'),
            user('u2', 'u1', '<ide_opened_file>foo.py</ide_opened_file><pasted_content id="1">讲解一下提交规则</pasted_content>',
                 2, 'm1111111', entrypoint='cli')])
        # CC 自动生成的 ai-title、手动改名（及清空后回退到 ai-title）、旁路 custom-title.json
        self.write('m2222222', [
            user('u1', None, slash, 3, 'm2222222', entrypoint='cli'),
            user('u2', 'u1', '第一条真提问', 4, 'm2222222', entrypoint='cli'),
            {'type': 'summary', 'summary': '旧摘要'},
            {'type': 'ai-title', 'aiTitle': 'Git 提交与合并规则解析'},
            {'type': 'custom-title', 'customTitle': '临时名字'},
            {'type': 'custom-title', 'customTitle': ''}])
        self.write('m3333333', [
            user('u1', None, '<bash-input>git status</bash-input><bash-stdout>clean</bash-stdout>', 5, 'm3333333'),
            {'type': 'ai-title', 'aiTitle': '自动标题'}])
        side_dir = os.path.join(self.proj, 'm3333333')
        os.makedirs(side_dir)
        with open(os.path.join(side_dir, 'custom-title.json'), 'w', encoding='utf-8') as f:
            json.dump({'customTitle': '旁路改名'}, f)
        cat = self.open()
        _, c1 = self.content(cat, 'file_m1111111')
        _, c2 = self.content(cat, 'file_m2222222')
        _, c3 = self.content(cat, 'file_m3333333')
        self.assertEqual((c1['title'], c1['first_prompt']), ('讲解一下提交规则', '讲解一下提交规则'))
        self.assertEqual(c2['title'], 'Git 提交与合并规则解析')
        self.assertEqual((c3['title'], c3['first_prompt']), ('旁路改名', '! git status'))

    def test_fork_gets_earlier_history_from_parent_and_a_marker(self):
        self.write('pppp0001', [user('p1', None, '最早的问题', 1, 'pppp0001'), asst('p2', 'p1', '最早的回答', 2, 'pppp0001'),
                                user('p3', 'p2', '压缩后的问题', 10, 'pppp0001'), asst('p4', 'p3', '压缩后的回答', 11, 'pppp0001'),
                                user('p5', 'p4', '复刻之后父会话才有的', 30, 'pppp0001')])
        # 复刻的记录从压缩处开始，只带 p3、p4 的副本
        self.write('ffff0002', [user('p3', None, '压缩后的问题', 10, 'pppp0001'), asst('p4', 'p3', '压缩后的回答', 11, 'pppp0001'),
                                user('f1', 'p4', '复刻里的新问题', 20, 'ffff0002'), asst('f2', 'f1', '复刻里的回答', 21, 'ffff0002')])
        self.session('local_parent', 'pppp0001')
        self.session('local_fork', 'ffff0002', forkedFromSessionId='local_parent')
        cat = self.open()
        s, c = self.content(cat, 'local_fork')
        self.assertEqual(self.texts(c['items'], 'user'), ['最早的问题', '压缩后的问题', '复刻里的新问题'])
        kinds = [it['kind'] for it in c['items']]
        self.assertEqual(kinds.count('fork'), 1)
        self.assertLess(kinds.index('fork'), len(kinds) - 2)
        self.assertEqual(kinds[kinds.index('fork') + 1], 'user')
        _, parent = self.content(cat, 'local_parent')
        self.assertEqual(len(self.texts(parent['items'], 'user')), 3)

    def test_rewound_message_goes_into_a_collapsed_branch(self):
        self.write('aaaa1111', [user('u1', None, '开头', 1, 'aaaa1111'), asst('a1', 'u1', '好的', 2, 'aaaa1111'),
                                user('u2', 'a1', '旧问法', 3, 'aaaa1111'), asst('a2', 'u2', '旧回答', 4, 'aaaa1111'),
                                user('u3', 'a1', '新问法', 5, 'aaaa1111'), asst('a3', 'u3', '新回答', 6, 'aaaa1111')])
        s, c = self.content(self.open(), 'file_aaaa1111')
        self.assertEqual(self.texts(c['items'], 'user'), ['开头', '新问法'])
        branch = [it for it in c['items'] if it['kind'] == 'branch']
        self.assertEqual(len(branch), 1)
        self.assertEqual(self.texts(branch[0]['items'], 'user') + self.texts(branch[0]['items'], 'asst'), ['旧问法', '旧回答'])
        self.assertEqual(c['n_user'], 2)

    def test_rewind_is_detected_through_hook_records_and_a_new_record_file(self):
        hook = lambda uuid, parent, n: {'type': 'system', 'subtype': 'stop_hook_summary', 'uuid': uuid, 'parentUuid': parent,
                                        'timestamp': ts(n), 'sessionId': 'aaaa1111'}
        # 旧的提问挂在一条钩子小结上；改写后应用换了一份记录文件，新的提问直接挂在上一条回复上
        self.write('aaaa1111', [user('u1', None, '开头', 1, 'aaaa1111'), asst('a1', 'u1', '好的', 2, 'aaaa1111'), hook('h1', 'a1', 3),
                                user('u2', 'h1', '说得太简略的旧问法', 4, 'aaaa1111'), asst('a2', 'u2', '对旧问法的回答', 5, 'aaaa1111')])
        self.write('bbbb2222', [user('u1', None, '开头', 1, 'bbbb2222'), asst('a1', 'u1', '好的', 2, 'bbbb2222'),
                                user('u3', 'a1', '补充了细节的新问法', 6, 'bbbb2222'), asst('a3', 'u3', '对新问法的回答', 7, 'bbbb2222')])
        self.session('local_s1', 'bbbb2222', prior=['aaaa1111'])
        s, c = self.content(self.open(), 'local_s1')
        self.assertEqual(self.texts(c['items'], 'user'), ['开头', '补充了细节的新问法'])
        branch = [it for it in c['items'] if it['kind'] == 'branch']
        self.assertEqual(len(branch), 1)
        self.assertEqual(self.texts(branch[0]['items'], 'asst'), ['对旧问法的回答'])

    def test_interrupt_then_new_message_is_not_a_rewind(self):
        # 中断后接着发的消息挂在中断标记上，是正常的下一条，不是改写
        self.write('aaaa1111', [user('u1', None, '开头', 1, 'aaaa1111'), asst('a1', 'u1', '好的', 2, 'aaaa1111'),
                                user('u2', 'a1', '第一个问题', 3, 'aaaa1111'),
                                user('s1', 'u2', '[Request interrupted by user]', 4, 'aaaa1111'),
                                user('u3', 's1', '换一个问题', 5, 'aaaa1111'), asst('a3', 'u3', '回答', 6, 'aaaa1111')])
        s, c = self.content(self.open(), 'file_aaaa1111')
        self.assertEqual(self.texts(c['items'], 'user'), ['开头', '第一个问题', '换一个问题'])
        self.assertEqual(c['n_branch'], 0)

    def test_parallel_tool_calls_are_not_mistaken_for_branches(self):
        use = lambda i: [{'type': 'tool_use', 'id': 't%d' % i, 'name': 'Bash', 'input': {'command': 'echo %d' % i}}]
        res = lambda i: [{'type': 'tool_result', 'tool_use_id': 't%d' % i, 'content': 'out %d' % i}]
        self.write('aaaa1111', [user('u1', None, '跑两个命令', 1, 'aaaa1111'),
                                asst('a1', 'u1', use(1), 2, 'aaaa1111'), asst('a2', 'a1', use(2), 2, 'aaaa1111'),
                                user('r1', 'a1', res(1), 3, 'aaaa1111'), user('r2', 'a2', res(2), 3, 'aaaa1111'),
                                asst('a3', 'r2', '都跑完了', 4, 'aaaa1111')])
        s, c = self.content(self.open(), 'file_aaaa1111')
        self.assertEqual(c['n_branch'], 0)
        tools = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']]
        self.assertEqual([load_tool(self.app.index, self.app.sources, t['use'], t['res'])['result'] for t in tools],
                         ['out 1', 'out 2'])

    def test_message_queued_during_a_reply_is_shown(self):
        queued = lambda uuid, prompt, mode, origin, n: {
            'type': 'attachment', 'uuid': uuid, 'parentUuid': 'a1', 'timestamp': ts(n), 'sessionId': 'aaaa1111',
            'attachment': {'type': 'queued_command', 'prompt': prompt, 'commandMode': mode, 'origin': origin}}
        self.write('aaaa1111', [user('u1', None, '开始', 1, 'aaaa1111'), asst('a1', 'u1', '进行中', 2, 'aaaa1111'),
                                queued('q1', '顺便把这个也做了', 'prompt', {'kind': 'human'}, 3),
                                queued('q2', '<task-notification>x</task-notification>', 'task-notification', {'kind': 'task-notification'}, 4)])
        s, c = self.content(self.open(), 'file_aaaa1111')
        prompts = [it for it in c['items'] if it['kind'] == 'user']
        self.assertEqual([p['text'] for p in prompts], ['开始', '顺便把这个也做了'])
        self.assertTrue(prompts[1]['queued'])

    def test_machine_text_is_separated_from_what_you_typed(self):
        self.write('aaaa1111', [
            user('u1', None, '真正的问题<system-reminder>机器加的</system-reminder>\n[Image: source: C:\\x\\1.png]', 1, 'aaaa1111'),
            user('u2', 'u1', 'I hit my usage limit while you were working, but it has reset now.', 2, 'aaaa1111'),
            user('u3', 'u2', '<task-notification>done</task-notification>', 3, 'aaaa1111', origin={'kind': 'task-notification'}),
            user('u4', 'u3', '只给模型看的', 4, 'aaaa1111', isMeta=True),
            asst('a1', 'u4', "You've hit your session limit", 5, 'aaaa1111', isApiErrorMessage=True)])
        s, c = self.content(self.open(), 'file_aaaa1111')
        self.assertEqual(self.texts(c['items'], 'user'), ['真正的问题'])
        self.assertEqual([it['kind'] for it in c['items']], ['user', 'auto', 'note', 'notice'])


class TurnTest(Case):
    def test_a_turn_separates_the_process_from_the_final_answer(self):
        use = [{'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'make'}}]
        self.write('aaaa1111', [
            user('u1', None, '帮我构建', 1, 'aaaa1111'),
            asst('a1', 'u1', '先看一下项目结构。', 2, 'aaaa1111'), asst('a2', 'a1', use, 3, 'aaaa1111'),
            user('r1', 'a2', [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'ok'}], 4, 'aaaa1111'),
            asst('a3', 'r1', '构建完成。', 65, 'aaaa1111'),
            user('s1', 'a3', '[Request interrupted by user]', 66, 'aaaa1111'),
            user('u2', 's1', '谢谢', 70, 'aaaa1111'), asst('a4', 'u2', '不客气。', 71, 'aaaa1111'),
            user('u3', 'a4', '再跑一次', 80, 'aaaa1111'), asst('a5', 'u3', use, 81, 'aaaa1111')])
        s, c = self.content(self.open(), 'file_aaaa1111')
        first, second, third = render.split_turns(c['items'])
        self.assertEqual([it['kind'] for it in first['steps']], ['asst', 'tools'])
        self.assertEqual([it['text'] for it in first['finals']], ['构建完成。'])
        self.assertEqual([it['kind'] for it in first['tail']], ['stop'])
        self.assertTrue(second['plain'])                    # 一问一答，没有过程可折
        self.assertEqual((third['finals'], third['plain']), ([], False))      # 还没等到最终答复
        page = render.session_page(s, c, render.ServerMode())
        self.assertEqual(page.count('<details class="steps" open>'), 2)
        self.assertIn('1 段说明 · 1 次工具调用 · 用时 1 分钟', page)
        self.assertEqual(render.duration(ts(0), '2026-01-01T02:05:00.000Z'), '2 小时 5 分')
        self.assertIn('这一轮没有最终答复', page)
        self.assertEqual(page.count('class="msg asst"'), 2)
        self.assertEqual(page.count('class="step"'), 1)
        self.assertNotIn('data-v="think"', page)
        self.assertIn('data-v="full"', page)
        self.assertIn('data-v="chat"', page)
        self.assertIn('data-v="result"', page)
        self.assertIn('结果：隐藏中间过程，只看提问与最终答复', page)
        self.assertIn('data-act="tocsort"', page)
        self.assertNotIn('class="jump"', page)
        css = render.static_text('app.css')
        self.assertIn('body.result details.steps', css)
        self.assertNotIn(':root{interpolate-size:allow-keywords}', css)

    def test_thinking_blocks_expand_by_default_in_full_view(self):
        self.write('t1111111', [
            user('u1', None, '想想看', 1, 't1111111'),
            asst('a1', 'u1', [{'type': 'thinking', 'thinking': '内部推理过程'}, {'type': 'text', 'text': '想好了'}], 2, 't1111111')])
        cat = self.open()
        s, c = self.content(cat, 'file_t1111111')
        page = render.session_page(s, c, render.ServerMode())
        self.assertIn('<details class="fold think" open><summary>思考过程<span class="hint">内部推理过程</span></summary>', page)
        self.assertIn('data-act="thinks">折叠全部思考</button>', page)
        self.assertIn('class="ib bar-nav" href="/"', page)
        self.assertIn('#i-back', page)
        self.assertIn('class="ib bar-nav" data-act="toc"', page)
        # 独立离线导出同样保留会话内搜索框 #fq
        self.assertIn('id="fq"', export_html(cat, s))


class ExtrasTest(Case):
    def test_subagent_transcript_is_linked_from_the_call_that_started_it(self):
        call = [{'type': 'tool_use', 'id': 'g1', 'name': 'Agent', 'input': {'description': '查资料', 'prompt': '去查'}}]
        self.write('aaaa1111', [
            user('u1', None, '调查一下', 1, 'aaaa1111'), asst('a1', 'u1', call, 2, 'aaaa1111'),
            user('r1', 'a1', [{'type': 'tool_result', 'tool_use_id': 'g1', 'content': '查到了'}], 9, 'aaaa1111',
                 toolUseResult={'agentId': 'abc123', 'totalToolUseCount': 1}),
            asst('a2', 'r1', '结论如下。', 10, 'aaaa1111')])
        sub = os.path.join(self.proj, 'aaaa1111', 'subagents')
        os.makedirs(sub)
        with open(os.path.join(sub, 'agent-abc123.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (user('s1', None, '去查', 3, 'aaaa1111', isSidechain=True, agentId='abc123'),
                      asst('s2', 's1', '子代理的发现', 4, 'aaaa1111', isSidechain=True, agentId='abc123')):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        cat = self.open()
        self.assertEqual(len(cat.sessions), 1)              # 子代理的记录不算独立会话
        s, c = self.content(cat, 'file_aaaa1111')
        self.assertIn('href="/agent/abc123"', render.session_page(s, c, render.ServerMode(cat.agents)))
        inner = cat.agent_content('abc123')
        self.assertEqual(self.texts(inner['items'], 'user') + self.texts(inner['items'], 'asst'), ['去查', '子代理的发现'])
        self.assertIs(cat.agent_owner('abc123'), s)
        status, body, _ = self.serve()('/agent/abc123')
        self.assertEqual(status, 200)
        self.assertIn('子代理的发现', body.decode())
        self.assertIn('回到会话', body.decode())
        self.assertIsNone(cat.agent_content('nope'))
        self.assertEqual(cat.search('子代理的发现'), [])     # 不混进会话搜索

    def test_details_carry_ids_models_and_token_usage(self):
        def reply(uuid, parent, mid, content, n, out):
            return asst(uuid, parent, content, n, 'bbbb2222', message={
                'role': 'assistant', 'id': mid, 'model': 'claude-test-1', 'content': content,
                'usage': {'input_tokens': 10, 'output_tokens': out, 'cache_read_input_tokens': 1000, 'cache_creation_input_tokens': 5}})

        say = lambda t: [{'type': 'text', 'text': t}]
        use = [{'type': 'tool_use', 'id': 't1', 'name': 'Edit', 'input': {'file_path': 'C:/work/proj/a.py', 'old_string': 'a', 'new_string': 'b'}}]
        self.write('aaaa1111', [user('u1', None, '第一条提问，写得比较长一些', 1, 'aaaa1111')])
        self.write('bbbb2222', [
            user('u1', None, '第一条提问，写得比较长一些', 1, 'bbbb2222'),
            # 一次回复拆成两行，各带同一份用量：只能算一次
            reply('a1', 'u1', 'msg_1', say('先改文件'), 2, 100), reply('a2', 'a1', 'msg_1', use, 2, 100),
            user('r1', 'a2', [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'ok'}], 3, 'bbbb2222'),
            reply('a3', 'r1', 'msg_2', say('改好了'), 4, 50),
            user('u2', 'a3', '继续', 5, 'bbbb2222'), reply('a4', 'u2', 'msg_3', say('好'), 6, 7)])
        self.session('local_s1', 'bbbb2222', prior=['aaaa1111'], model='claude-test-1', effort='high', permissionMode='auto',
                     completedTurns=2, writtenBranches=['C:/work/proj' + chr(0) + 'feature-x'],
                     postTurnSummary={'status_category': 'completed', 'status_detail': 'done', 'needs_action': ''})
        cat = self.open()
        s, c = self.content(cat, 'local_s1')
        info = json.loads(json.dumps(cat.info(s)))          # 必须能原样转成 JSON
        self.assertEqual((info['id'], info['cli'], info['resume']), ('local_s1', 'bbbb2222', 'claude --resume bbbb2222'))
        self.assertEqual([(f['id'], f['current']) for f in info['files']], [('aaaa1111', False), ('bbbb2222', True)])
        u = info['usage']
        self.assertEqual((u['n'], u['input'], u['output'], u['cache_read'], u['cache_write']), (3, 30, 157, 3000, 15))
        self.assertEqual([(m['model'], m['n'], m['priced']) for m in u['models']], [('claude-test-1', 3, False)])
        self.assertEqual((u['cost'], u['unpriced']), (0, 3))           # 没有价格的模型不计费，单独记数
        counts = info['counts']
        self.assertEqual((counts['prompts'], counts['tools'], counts['changed'], counts['records']), (2, 1, 1, 2))
        self.assertEqual((info['effort'], info['turns'], info['branches'], info['status']['status_detail']), ('high', 2, ['feature-x'], 'done'))
        self.assertEqual(c['last_prompt'], '第一条提问，写得比较长一些')        # “继续”太短，不拿来当“最近在做什么”
        page = render.session_page(s, c, render.ServerMode(), info=info)
        self.assertIn('data-copy="local_s1"', page)
        self.assertIn('<script type="application/json" id="info">', page)

    def test_refresh_only_replaces_blocks_that_changed(self):
        def keys(page):
            return re.findall(r'<(?:article class="turn"|div class="day"|div class="forkline"|details class="fold branch") data-k="(\w+)"', page)

        self.write('aaaa1111', [user('u1', None, '第一轮', 1, 'aaaa1111'), asst('a1', 'u1', '答一', 2, 'aaaa1111'),
                                user('u2', 'a1', '第二轮', 3, 'aaaa1111'), asst('a2', 'u2', '答二（还没说完', 4, 'aaaa1111')])
        cat = self.open()
        s, c = self.content(cat, 'file_aaaa1111')
        before = keys(render.session_page(s, c, render.ServerMode()))
        self.assertEqual(len(before), 3)                    # 日期分隔 + 两轮
        self.write('aaaa1111', [asst('a3', 'a2', '说完了）', 5, 'aaaa1111'), user('u3', 'a3', '第三轮', 6, 'aaaa1111')], mode='a')
        cat.refresh(force=True)
        s, c = self.content(cat, 'file_aaaa1111')
        after = keys(render.session_page(s, c, render.ServerMode()))
        self.assertEqual(after[:2], before[:2])             # 没变的块指纹不变，页面上原样保留
        self.assertNotEqual(after[2], before[2])            # 第二轮多了内容
        self.assertEqual(len(after), 4)                     # 新增第三轮

    def test_queued_images_sent_files_and_tool_screenshots_are_shown(self):
        img = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': base64.b64encode(PNG).decode()}}
        picture = os.path.join(self.tmp.name, 'chart.png')
        with open(picture, 'wb') as f:
            f.write(PNG)
        send = [{'type': 'tool_use', 'id': 'f1', 'name': 'SendUserFile',
                 'input': {'files': [picture, os.path.join(self.tmp.name, 'gone.pptx')], 'caption': '图表和幻灯片'}}]
        shot = [{'type': 'tool_use', 'id': 'b1', 'name': 'Read', 'input': {'file_path': 'x.png'}}]
        self.write('aaaa1111', [
            user('u1', None, '开始', 1, 'aaaa1111'), asst('a1', 'u1', shot, 2, 'aaaa1111'),
            user('r1', 'a1', [{'type': 'tool_result', 'tool_use_id': 'b1', 'content': [img]}], 3, 'aaaa1111'),
            {'type': 'attachment', 'uuid': 'q1', 'parentUuid': 'r1', 'timestamp': ts(4), 'sessionId': 'aaaa1111',
             'attachment': {'type': 'queued_command', 'commandMode': 'prompt', 'origin': {'kind': 'human'},
                            'prompt': [{'type': 'text', 'text': '再看这张'}, img]}},
            asst('a2', 'q1', send, 5, 'aaaa1111'), asst('a3', 'a2', '都发给你了。', 6, 'aaaa1111')])
        s, c = self.content(self.open(), 'file_aaaa1111')
        queued = [it for it in c['items'] if it['kind'] == 'user'][1]
        self.assertEqual(load_image(self.app.index, queued['imgs'][0]), (PNG, 'image/png'))
        sent = [it for it in c['items'] if it['kind'] == 'sent'][0]
        self.assertEqual(load_sent_image(self.app.index, sent['files'][0][1]), (PNG, 'image/png'))
        self.assertIsNone(load_sent_image(self.app.index, sent['files'][1][1]))             # 不是图片，也已不存在
        tool = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']][0]
        self.assertIsNone(load_sent_image(self.app.index, tool['use'] + '.0'))              # 只认 SendUserFile 记下的路径
        page = render.session_page(s, c, render.ServerMode())
        self.assertIn('class="thumbs"><img class="pic" loading="lazy" src="/img/%s"' % tool['imgs'][0], page)
        self.assertIn('src="/sent/%s"' % sent['files'][0][1], page)
        self.assertIn('gone.pptx<small>已不在原位置</small>', page)
        self.assertIn('图表和幻灯片', page)


class SearchAndDetailsTest(Case):
    def build(self):
        img = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': base64.b64encode(PNG).decode()}}
        os.makedirs(os.path.join(self.proj, 'aaaa1111', 'tool-results'))
        self.saved = os.path.join(self.proj, 'aaaa1111', 'tool-results', 'big.txt')
        with open(self.saved, 'w', encoding='utf-8') as f:
            f.write('完整的长输出' * 100)
        self.secret = os.path.join(self.tmp.name, 'secret.txt')
        with open(self.secret, 'w', encoding='utf-8') as f:
            f.write('不该被读到')
        self.write('aaaa1111', [
            user('u1', None, [{'type': 'text', 'text': '看这张图里的蓝鲸'}, img], 1, 'aaaa1111'),
            asst('a1', 'u1', [{'type': 'text', 'text': '图里是一头蓝鲸。'},
                              {'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'grep -r 独角兽 .'}}], 2, 'aaaa1111'),
            user('r1', 'a1', [{'type': 'tool_result', 'tool_use_id': 't1', 'content': [
                {'type': 'text', 'text': '<persisted-output>\nFull output saved to: %s\n\nPreview: 找到独角兽' % self.saved}, img]}], 3, 'aaaa1111'),
            asst('a2', 'r1', [{'type': 'tool_use', 'id': 't2', 'name': 'Read', 'input': {'file_path': 'x'}}], 4, 'aaaa1111'),
            user('r2', 'a2', [{'type': 'tool_result', 'tool_use_id': 't2', 'content': 'Full output saved to: %s' % self.secret, 'is_error': True}], 5, 'aaaa1111')])
        # 复刻的文件里有同一批消息的副本
        self.write('ffff0002', [user('u1', None, [{'type': 'text', 'text': '看这张图里的蓝鲸'}, img], 1, 'aaaa1111'),
                                user('f1', 'u1', '复刻后又问了蓝鲸', 9, 'ffff0002')])
        self.session('local_a', 'aaaa1111')
        self.session('local_f', 'ffff0002', forkedFromSessionId='local_a')
        return self.open()

    def test_search_counts_copied_messages_once_and_can_include_tools(self):
        cat = self.build()
        groups = {g['session'].id: g for g in cat.search('蓝鲸')}
        self.assertEqual(groups['local_a']['n'], 2)
        self.assertEqual(groups['local_f']['n'], 1)
        self.assertEqual(groups['local_a']['hits'][0]['anchor'], 'm-u1')
        self.assertEqual(cat.search('独角兽'), [])
        hit = cat.search('独角兽', tools=True)[0]['hits']
        self.assertEqual(sorted(h['anchor'] for h in hit), ['r-r1', 't-a1'])
        self.assertEqual(cat.search('100%'), [])
        # 多个词：每个都要出现在同一条消息里
        self.assertEqual(sum(g['n'] for g in cat.search('蓝鲸 复刻')), 1)
        self.assertEqual(cat.search('蓝鲸 独角兽'), [])
        self.assertEqual(cat.search('   '), [])

    def test_forks_are_listed_under_their_parent_and_state_tracks_new_records(self):
        cat = self.build()
        entries = self.app.entries()
        self.assertEqual([(s.id, depth) for s, _, depth, _ in entries], [('local_a', 0), ('local_f', 1)])
        self.assertEqual(entries[0][3], entries[1][1]['last'])      # 家族按最近活动的成员排序
        state = lambda: (cat.state(), cat.state(cat.by_page[entries[0][0].page]), cat.state(cat.by_page[entries[1][0].page]))
        before = state()
        self.write('ffff0002', [user('f2', 'f1', '又来一条', 12, 'ffff0002')], mode='a')
        cat.refresh(force=True)
        after = state()
        self.assertNotEqual(after[0], before[0])
        self.assertEqual(after[1], before[1])       # 原会话没有新记录
        self.assertNotEqual(after[2], before[2])

    def test_changed_files_are_summarised(self):
        edit = lambda i, path: [{'type': 'tool_use', 'id': 'e%d' % i, 'name': 'Edit', 'input': {'file_path': path, 'old_string': 'a', 'new_string': 'b'}}]
        long_path = 'C:/work/proj/' + 'deep/' * 30 + 'file.py'
        self.write('eeee0001', [user('u1', None, '改一下', 1, 'eeee0001'),
                                asst('a1', 'u1', edit(1, long_path), 2, 'eeee0001'), asst('a2', 'a1', edit(2, long_path), 3, 'eeee0001'),
                                asst('a3', 'a2', [{'type': 'tool_use', 'id': 'b1', 'name': 'Bash', 'input': {'command': 'ls'}}], 4, 'eeee0001')])
        s, c = self.content(self.open(), 'file_eeee0001')
        self.assertEqual(c['changed'], [(long_path, 2, 'a1')])
        page = render.session_page(s, c, render.ServerMode())
        self.assertIn('修改过 1 个文件', page)
        self.assertIn('href="#t-a1"', page)

    def test_images_and_full_tool_output_load_on_demand(self):
        cat = self.build()
        s, c = self.content(cat, 'local_a')
        prompt = [it for it in c['items'] if it['kind'] == 'user'][0]
        self.assertEqual(load_image(self.app.index, prompt['imgs'][0]), (PNG, 'image/png'))
        t1, t2 = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']]
        d = load_tool(self.app.index, self.app.sources, t1['use'], t1['res'])
        self.assertEqual(d['input'], {'command': 'grep -r 独角兽 .'})
        self.assertIn('找到独角兽', d['result'])
        self.assertTrue(d['full'].startswith('完整的长输出'))
        self.assertEqual(load_image(self.app.index, d['images'][0]), (PNG, 'image/png'))
        # 记录里写着的路径如果不在 tool-results 目录下，不读
        d2 = load_tool(self.app.index, self.app.sources, t2['use'], t2['res'])
        self.assertIsNone(d2['full'])
        self.assertTrue(d2['error'])
        self.assertIsNone(load_image(self.app.index, '999.0.0'))
        self.assertIsNone(load_image(self.app.index, 'x.y.z'))

    def test_export_is_self_contained(self):
        cat = self.build()
        s, c = self.content(cat, 'local_a')
        page = export_html(cat, s)
        self.assertIn('grep -r 独角兽', page)
        self.assertIn('data:image/png;base64,', page)
        self.assertNotIn('/api/tool', page)
        self.assertNotIn('/static/', page)
        # 独立导出只内嵌会话页所需脚本，不夹带索引页或统计页代码
        self.assertIn('window.ST', page)
        self.assertNotIn('buildQuips', page)
        self.assertNotIn('/api/search', page)
        self.assertIn('看这张图里的蓝鲸', export_markdown(cat, s))

    def test_http_server(self):
        cat = self.build()
        get = self.serve()
        s, c = self.content(cat, 'local_a')
        status, body, _ = get('/')
        self.assertEqual(status, 200)
        idx_text = body.decode()
        self.assertIn('local_a', idx_text)
        self.assertIn('/static/index.js', idx_text)
        self.assertNotIn('/static/stats.js', idx_text)
        self.assertNotIn('/static/session.js', idx_text)
        status, body, _ = get('/stats')
        self.assertEqual(status, 200)
        self.assertIn('/static/stats.js', body.decode())
        self.assertNotIn('/static/index.js', body.decode())
        status, body, r = get('/s/' + s.page)
        self.assertEqual(status, 200)
        sess_text = body.decode()
        self.assertIn('图里是一头蓝鲸', sess_text)
        self.assertIn('/static/session.js', sess_text)
        self.assertNotIn('/static/stats.js', sess_text)
        self.assertIn("script-src 'self'", r.getheader('Content-Security-Policy'))
        t1 = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']][0]
        status, body, _ = get('/api/tool?u=%s&r=%s' % (t1['use'], t1['res']))
        tool = json.loads(body)
        self.assertEqual(tool['input']['command'], 'grep -r 独角兽 .')
        self.assertEqual(get(tool['images'][0])[1], PNG)
        found = json.loads(get('/api/search?q=%E8%93%9D%E9%B2%B8')[1])
        self.assertEqual(found['total'], 3)
        self.assertEqual(get('/export/%s.md' % s.page)[0], 200)
        self.assertEqual(get('/s/nope')[0], 404)
        self.assertEqual(get('/local?p=' + self.secret.replace(os.sep, '/'))[0], 404)
        self.assertEqual(get('/', host='evil.example.com')[0], 403)
        self.assertEqual(json.loads(get('/api/state?page=' + s.page)[1])['sig'], cat.state(s))
        for asset in ('theme.js', 'core.js', 'info.js', 'session.js', 'index.js', 'stats.js', 'app.css', 'icon.svg'):
            self.assertEqual(get('/static/' + asset)[0], 200)
        self.assertEqual(get('/static/app.js')[0], 404)
        self.assertEqual(get('/static/../server.py')[0], 404)
        info = json.loads(get('/api/info?page=' + s.page)[1])
        self.assertEqual((info['id'], info['cli'], info['children'][0]['title']), ('local_a', 'aaaa1111', 'local_f'))
        self.assertEqual(get('/api/info?page=nope')[0], 404)

    def test_index_cache_and_provider_registry(self):
        cat = self.build()
        h1 = self.app.index_html()
        cached_key = self.app._index_cache[0]
        h2 = self.app.index_html()
        self.assertEqual(self.app._index_cache[0], cached_key)
        self.assertIn('<time id="synced">', h2)
        self.assertEqual(len(cat.index.nonempty_files()), 2)
        # 写入新记录并刷新后，首页缓存键失效并重渲染
        self.write('ffff0002', [user('f8', 'f1', '缓存失效测试', 25, 'ffff0002')], mode='a')
        cat.refresh(force=True)
        h3 = self.app.index_html()
        self.assertNotEqual(self.app._index_cache[0], cached_key)
        self.assertIn('缓存失效测试', h3)
        # 来源注册表与工具集合一致性
        self.assertEqual(providers.PROVIDER_KEYS, ('claude', 'codex', 'gemini'))
        for k, p in providers.PROVIDERS.items():
            self.assertEqual(p.key, k)
            self.assertTrue(p.edit_tools)
            self.assertTrue(callable(p.module.content))
            self.assertTrue(callable(p.module.file_cli))
            self.assertTrue(callable(p.module.finalize_meta))
        self.assertTrue({'Edit', 'apply_patch', 'edit_file'}.issubset(providers.EDIT_TOOLS))

    def test_persistent_summary_cache_fts_gzip_etag_and_turn_cache(self):
        import gzip
        import http.client
        from sessiontool.sessions import Catalog

        cat = self.build()
        # 首次 entries() 写入 SQLite sess_cache；新建 Catalog 实例时应直接命中持久化摘要缓存
        entries1 = self.app.entries()
        self.assertEqual(len(entries1), 2)
        fresh = Catalog(self.app.index)
        fresh.refresh(force=True)
        # 如果再次命中磁盘缓存，summaries() 不应触发任何 merged() 解析
        orig_merged = fresh.merged
        called = []
        fresh.merged = lambda *a, **kw: (called.append(1), orig_merged(*a, **kw))[1]
        sums = fresh.summaries()
        self.assertEqual(called, [])
        self.assertEqual(len(sums), 2)
        # FTS5 三字符及以上中文/英文搜索、带引号词与 tools=True 跨字段多词搜索
        self.assertEqual(len(cat.search('蓝鲸')), 2)
        self.assertEqual(len(cat.search('复刻后又问')), 1)
        self.assertEqual(len(cat.search('蓝鲸 独角兽', tools=False)), 0)
        self.assertEqual(len(cat.search('蓝鲸 独角兽', tools=True)), 1)
        self.assertEqual(cat.search('foo"bar'), [])
        # 会话页增量轮次缓存：追加新轮后复用前缀轮次，与冷渲染结果完全一致
        s = [x for x in cat.sessions if x.id == 'local_f'][0]
        v1 = self.app.view(s)
        self.write('ffff0002', [user('f2', 'f1', '新增一轮验证前缀缓存', 20, 'ffff0002'),
                                asst('f3', 'f2', '缓存复用回答', 21, 'ffff0002')], mode='a')
        cat.refresh(force=True)
        s2 = cat.by_page[s.page]
        v2 = self.app.view(s2)
        cold = render.session_view(s2, cat.content(s2), render.ServerMode(cat.agents),
                                   (s2.parent.page, cat.summary(s2.parent)['title']), cat.state(s2), info=cat.info(s2))
        self.assertEqual(v2['keys'], cold['keys'])
        self.assertEqual(v2['blocks'], cold['blocks'])
        self.assertEqual(v2['toc'], cold['toc'])
        self.assertEqual(v2['keys'][:len(v1['keys'])], v1['keys'])
        # HTTP gzip 压缩与静态资源 ETag / 304
        self.serve()
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        con.request('GET', '/', headers={'Host': '127.0.0.1:%d' % self.port, 'Accept-Encoding': 'gzip'})
        r = con.getresponse()
        raw = r.read()
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader('Content-Encoding'), 'gzip')
        self.assertIn('local_a', gzip.decompress(raw).decode('utf-8'))
        con.request('GET', '/static/core.js', headers={'Host': '127.0.0.1:%d' % self.port, 'Accept-Encoding': 'gzip'})
        r2 = con.getresponse()
        raw2 = r2.read()
        etag = r2.getheader('ETag')
        self.assertEqual(r2.status, 200)
        self.assertTrue(etag)
        self.assertEqual(r2.getheader('Content-Encoding'), 'gzip')
        self.assertIn('window.ST', gzip.decompress(raw2).decode('utf-8'))
        con.request('GET', '/static/core.js', headers={'Host': '127.0.0.1:%d' % self.port, 'If-None-Match': etag})
        r3 = con.getresponse()
        r3.read()
        self.assertEqual(r3.status, 304)
        con.close()

    def test_claude_session_owner_mode_peer_and_new_tools(self):
        calls = [
            {'type': 'tool_use', 'id': 't1', 'name': 'mcp__ccd_turn__update_plan',
             'input': {'scope': '优化索引', 'items': [{'title': '建 FTS5', 'status': 'in_progress'}]}},
            {'type': 'tool_use', 'id': 't2', 'name': 'mcp__ccd_turn__wrap_up', 'input': {'recap': '已完成优化'}},
            {'type': 'tool_use', 'id': 't3', 'name': 'AskUserQuestion', 'input': {'questions': [{'question': '是否启用缓存？'}]}},
            {'type': 'tool_use', 'id': 't4', 'name': 'SendMessage', 'input': {'to': 'worker-1', 'summary': '请检查测试'}},
            {'type': 'tool_use', 'id': 't5', 'name': 'TaskStop', 'input': {'task_id': 'bg-9'}},
            {'type': 'tool_use', 'id': 't6', 'name': 'TaskUpdate', 'input': {'taskId': '3', 'status': 'completed', 'subject': '补齐提示'}},
            {'type': 'tool_use', 'id': 't7', 'name': 'Mark chapter', 'input': {'title': '第一阶段收尾'}},
            {'type': 'tool_use', 'id': 't8', 'name': 'SubagentHandback', 'input': {'message': '排查完毕'}},
            {'type': 'tool_use', 'id': 't9', 'name': 'ScheduleWakeup', 'input': {'stop': True}},
            {'type': 'tool_use', 'id': 't10', 'name': 'mcp__Claude_Browser__javascript_tool',
             'input': {'action': 'javascript_exec', 'text': 'document.title'}},
            {'type': 'tool_use', 'id': 't11', 'name': 'mcp__plugin_bio-research_pubmed__get_article_metadata',
             'input': {'pmids': ['12345', '67890']}},
        ]
        self.write('c9990001', [
            {'type': 'session-owner', 'accountUuid': 'acct-owner-1', 'organizationUuid': 'org-owner-1', 'sessionId': 'c9990001'},
            {'type': 'mode', 'mode': 'acceptEdits', 'sessionId': 'c9990001'},
            user('u1', None, '开始优化', 1, 'c9990001', entrypoint='cli', gitBranch='perf-opt'),
            user('p1', 'u1', '队友回报进度', 2, 'c9990001', origin={'kind': 'peer'}),
            asst('a1', 'p1', calls, 3, 'c9990001', effort='xhigh', message={
                'role': 'assistant', 'id': 'msg_c9', 'model': 'claude-opus-5-5', 'content': calls,
                'usage': {'input_tokens': 1000, 'output_tokens': 100, 'cache_read_input_tokens': 0,
                          'cache_creation_input_tokens': 0, 'service_tier': 'priority'}}),
        ])
        cat = self.open()
        s = [x for x in cat.sessions if x.id == 'file_c9990001'][0]
        self.assertEqual((s.account, s.org, s.permission, s.model, s.effort, s.branches),
                         ('acct-owner-1', 'org-owner-1', 'acceptEdits', 'claude-opus-5-5', 'xhigh', ['perf-opt']))
        c = cat.content(s)
        # peer 消息归入 note，不计入用户提问
        self.assertEqual(c['n_user'], 1)
        self.assertEqual([it['kind'] for it in c['items']], ['user', 'note', 'tools'])
        hints = [(t['name'], t['hint']) for t in c['items'][2]['tools']]
        self.assertEqual(hints, [
            ('mcp__ccd_turn__update_plan', '优化索引'),
            ('mcp__ccd_turn__wrap_up', '已完成优化'),
            ('AskUserQuestion', '是否启用缓存？'),
            ('SendMessage', 'worker-1: 请检查测试'),
            ('TaskStop', 'bg-9'),
            ('TaskUpdate', '#3 completed 补齐提示'),
            ('Mark chapter', '第一阶段收尾'),
            ('SubagentHandback', '排查完毕'),
            ('ScheduleWakeup', '停止'),
            ('mcp__Claude_Browser__javascript_tool', 'javascript_exec: document.title'),
            ('mcp__plugin_bio-research_pubmed__get_article_metadata', '12345, 67890'),
        ])
        # service_tier='priority' 触发 2 倍快速模式计价
        self.assertAlmostEqual(c['usage']['cost'], (1000 * 4 + 100 * 20) * 2 / 1e6, places=8)

    def test_claude_subagent_meta_and_shared_mid_summary_consistency(self):
        # 1) Claude 子代理的 .meta.json 补齐名称、角色、完成状态，并在 /agent/<id> 展示用量与详情抽屉
        call = [{'type': 'tool_use', 'id': 'g1', 'name': 'Agent', 'input': {'description': '核查接口', 'prompt': '检查'}}]
        self.write('s1110001', [
            user('u1', None, '主会话任务', 1, 's1110001'),
            asst('a1', 'u1', call, 2, 's1110001'),
            user('r1', 'a1', [{'type': 'tool_result', 'tool_use_id': 'g1', 'content': '完成'}], 5, 's1110001',
                 toolUseResult={'agentId': 'sub999'}),
            {'type': 'system', 'subtype': 'compact_boundary', 'uuid': 'cp1', 'parentUuid': 'r1', 'timestamp': ts(6),
             'sessionId': 's1110001', 'compactMetadata': {'trigger': 'auto', 'preTokens': 120000}},
        ])
        sub = os.path.join(self.proj, 's1110001', 'subagents')
        os.makedirs(sub)
        with open(os.path.join(sub, 'agent-sub999.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                user('x1', None, '检查接口', 3, 's1110001', isSidechain=True, agentId='sub999'),
                asst('x2', 'x1', '接口正常', 4, 's1110001', isSidechain=True, agentId='sub999', effort='high', message={
                    'role': 'assistant', 'id': 'msg_sub9', 'model': 'claude-haiku-5-5',
                    'content': [{'type': 'text', 'text': '接口正常'}],
                    'usage': {'input_tokens': 1000, 'output_tokens': 200, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}),
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        with open(os.path.join(sub, 'agent-sub999.meta.json'), 'w', encoding='utf-8') as f:
            json.dump({'agentType': 'general-purpose', 'description': '核查接口子代理', 'finished': True}, f, ensure_ascii=False)
        # 2) 批量 summaries() 遇到跨文件重复 mid（复刻/复制文件带各自 sid）时与 content() 保持一致
        shared_msg = {'role': 'assistant', 'id': 'msg_dup_1', 'model': 'claude-haiku-5-5',
                      'content': [{'type': 'text', 'text': '回复'}],
                      'usage': {'input_tokens': 500, 'output_tokens': 100, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}
        for idx_i, cli in enumerate(('d1110001', 'd2220002', 'd3330003', 'd4440004')):
            self.write(cli, [
                user('u1', None, '问题 %d' % idx_i, 10 + idx_i, cli),
                asst('a1', 'u1', '回复', 11 + idx_i, cli, message=shared_msg if idx_i < 2 else dict(shared_msg, id='msg_u_%d' % idx_i)),
            ])
        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        s_main = by['file_s1110001']
        main_html = self.app.session_html(s_main)
        self.assertIn('查看子代理（核查接口子代理）→', main_html)
        self.assertIn('（120k tokens）', main_html)
        self.assertNotIn('→ ? tokens', main_html)
        status, body, _ = self.serve()('/agent/sub999')
        self.assertEqual(status, 200)
        ag_html = body.decode()
        self.assertIn('Haiku 5.5 · high', ag_html)
        self.assertIn('<span class="badge">子代理</span>', ag_html)
        self.assertIn('<span class="badge">已结束</span>', ag_html)
        self.assertIn('<script type="application/json" id="info">', ag_html)
        self.assertIn('data-act="info"', ag_html)
        ag_info = cat.agent_info('sub999')
        self.assertTrue(ag_info['is_agent'])
        self.assertEqual((ag_info['agent_state'], ag_info['agent_role'], ag_info['usage']['n']), ('finished', 'general-purpose', 1))
        sums = cat.summaries()
        self.assertEqual(sums['file_d1110001']['usage']['n'], 1)
        self.assertEqual(sums['file_d2220002']['usage']['n'], 1)

    def test_refresh_button_rereads_the_disk_at_once(self):
        cat = self.build()
        get = self.serve()
        s, _ = self.content(cat, 'local_f')
        self.assertNotIn('刚刚写进磁盘', get('/s/' + s.page)[1].decode())
        self.write('ffff0002', [user('f9', 'f1', '刚刚写进磁盘', 30, 'ffff0002')], mode='a')
        # 普通打开两秒内不重复同步；带 fresh=1（刷新按钮）则立刻重读
        self.assertNotIn('刚刚写进磁盘', get('/s/' + s.page)[1].decode())
        self.assertIn('刚刚写进磁盘', get('/s/' + s.page + '?fresh=1')[1].decode())
        self.assertIn('刚刚写进磁盘', get('/?fresh=1')[1].decode())

    def test_lazy_template_and_pre_gzip_responses(self):
        import gzip
        import http.client
        cat = self.build()
        s, _ = self.content(cat, 'local_a')
        raw1, gz1 = self.app.session_response(s)
        html_srv = raw1.decode('utf-8')
        self.assertIn('<template class="lazy-b"><details class="tool"', html_srv)
        # 独立导出不含惰性 template 包裹的工具块，确保离线可无 JS 直接展开
        exported = export_html(cat, s)
        self.assertNotIn('<template class="lazy-b"><details', exported)
        # 缓存命中后再次取响应对象引用完全复用，且不重跑 cat.info
        orig_info = cat.info
        called = []
        cat.info = lambda x: (called.append(1), orig_info(x))[1]
        try:
            raw2, gz2 = self.app.session_response(s)
            self.assertEqual(called, [])
            self.assertIs(raw1, raw2)
            self.assertIs(gz1, gz2)
        finally:
            cat.info = orig_info
        # HTTP 层直接返回预压缩 gzip（会话页与统计接口）
        self.serve()
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        for path in ('/s/' + s.page, '/api/stats?days=0'):
            con.request('GET', path, headers={'Host': '127.0.0.1:%d' % self.port, 'Accept-Encoding': 'gzip'})
            r = con.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            if r.getheader('Content-Encoding') == 'gzip':
                body = gzip.decompress(body)
            self.assertTrue(len(body) > 0)
        con.close()

    def test_zeroed_duplicate_and_streaming_usage_dedup(self):
        from sessiontool import stats
        # 文件名排序更早的副本带全零 usage，原始文件里同 mid 有流式增长的 out=10 -> out=250
        self.write('aaaa0001', [
            user('u1', None, '复刻副本', 1, 'aaaa0001'),
            asst('a1', 'u1', '答复', 2, 'aaaa0001', message={
                'role': 'assistant', 'id': 'msg_stream', 'model': 'claude-opus-5-5',
                'content': [{'type': 'text', 'text': '答复'}],
                'usage': {'input_tokens': 0, 'output_tokens': 0, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}),
        ])
        self.write('zzzz9999', [
            user('u1', None, '原始提问', 1, 'zzzz9999'),
            asst('a1a', 'u1', '前半段', 2, 'zzzz9999', message={
                'role': 'assistant', 'id': 'msg_stream', 'model': 'claude-opus-5-5',
                'content': [{'type': 'text', 'text': '前半段'}],
                'usage': {'input_tokens': 100, 'output_tokens': 10, 'cache_read_input_tokens': 500, 'cache_creation_input_tokens': 0}}),
            asst('a1b', 'a1a', '完整答复', 2, 'zzzz9999', message={
                'role': 'assistant', 'id': 'msg_stream', 'model': 'claude-opus-5-5',
                'content': [{'type': 'text', 'text': '完整答复'}],
                'usage': {'input_tokens': 100, 'output_tokens': 250, 'cache_read_input_tokens': 500, 'cache_creation_input_tokens': 0}}),
        ])
        cat = self.open()
        s_orig = [x for x in cat.sessions if x.id == 'file_zzzz9999'][0]
        u = cat.content(s_orig)['usage']
        st = stats.compute(cat, src='claude', days=0)
        self.assertEqual((u['n'], u['input'], u['output'], u['cache_read']), (1, 100, 250, 500))
        self.assertEqual((st['total']['n'], st['total']['output']), (1, 250))
        self.assertAlmostEqual(st['total']['cost'], u['cost'], places=8)
        self.assertAlmostEqual(st['top'][0]['cost'], u['cost'], places=8)

    def test_chunked_long_session_slots_api_chunk_and_api_find(self):
        # 构造 70 轮会话（超过 CHUNK_BLOCKS=60），含工具调用、思考过程与压缩摘要
        recs = []
        prev = None
        for i in range(70):
            u_id, a_id, r_id, f_id = 'u%03d' % i, 'a%03d' % i, 'r%03d' % i, 'f%03d' % i
            recs.append(user(u_id, prev, '第 %d 轮提问%s' % (i + 1, ' 特殊关键词Alpha' if i == 55 else ''), i * 4 + 1, 'long0001'))
            recs.append(asst(a_id, u_id, [
                {'type': 'thinking', 'thinking': '第 %d 轮内部推理%s' % (i + 1, ' 仅思考可见Beta' if i == 40 else '')},
                {'type': 'tool_use', 'id': 'call_%d' % i, 'name': 'Edit',
                 'input': {'file_path': 'C:/work/proj/f%d.py' % i, 'old_string': 'a', 'new_string': 'b'}}],
                i * 4 + 2, 'long0001'))
            recs.append(user(r_id, a_id, [{'type': 'tool_result', 'tool_use_id': 'call_%d' % i, 'content': 'ok'}],
                             i * 4 + 3, 'long0001'))
            recs.append(asst(f_id, r_id, '第 %d 轮最终答复%s' % (i + 1, ' 结果关键词Gamma' if i == 62 else ''),
                             i * 4 + 4, 'long0001'))
            prev = f_id
        # 追加一条压缩摘要验证 lazy-b 包裹
        recs.append(user('sum1', prev, '这是一段很长的上下文压缩摘要正文', 300, 'long0001', isCompactSummary=True))
        self.write('long0001', recs)
        cat = self.open()
        s = [x for x in cat.sessions if x.id == 'file_long0001'][0]
        v = self.app.view(s)
        self.assertTrue(v['chunked'])
        self.assertEqual(len(v['anchors']), len(v['blocks']))
        html_srv = self.app.session_html(s)
        self.assertIn('data-chunked="1"', html_srv)
        self.assertIn('<div class="slot" data-k="', html_srv)
        self.assertIn('data-a="m-u055"', html_srv)
        # 初始页面只内联前段，第 60 轮正文暂不出现在首屏 HTML 中
        self.assertNotIn('结果关键词Gamma', html_srv)
        # 离线导出不启用分块，完整包含全部轮次与压缩摘要正文
        exported = export_html(cat, s)
        self.assertNotIn('data-chunked="1"', exported)
        self.assertNotIn('<div class="slot"', exported)
        self.assertIn('结果关键词Gamma', exported)
        self.assertIn('这是一段很长的上下文压缩摘要正文', exported)
        # /api/chunk 按范围与按锚点精准返回
        get = self.serve()
        st1, b1, _ = get('/api/chunk?page=%s&start=50&end=58' % s.page)
        self.assertEqual(st1, 200)
        j1 = json.loads(b1)
        self.assertEqual((j1['start'], len(j1['blocks'])), (50, 8))
        self.assertIn('特殊关键词Alpha', ''.join(j1['blocks']))
        st2, b2, _ = get('/api/chunk?page=%s&anchor=t-a062' % s.page)
        self.assertEqual(st2, 200)
        j2 = json.loads(b2)
        self.assertGreaterEqual(j2['bi'], 60)
        self.assertIn('id="t-a062"', ''.join(j2['blocks']))
        self.assertIn('结果关键词Gamma', ''.join(j2['blocks']))
        # 压缩摘要在服务端块内被 lazy-b 包裹
        st3, b3, _ = get('/api/chunk?page=%s&anchor=m-sum1' % s.page)
        self.assertIn('<template class="lazy-b"><div class="body">', ''.join(json.loads(b3)['blocks']))
        # /api/find 遵守 full / chat / result 视图范围
        f_full = json.loads(get('/api/find?page=%s&q=Beta&view=full' % s.page)[1])
        f_chat = json.loads(get('/api/find?page=%s&q=Beta&view=chat' % s.page)[1])
        f_res = json.loads(get('/api/find?page=%s&q=Gamma&view=result' % s.page)[1])
        self.assertEqual(f_full['total'], 1)
        self.assertEqual(f_chat['total'], 0)
        self.assertEqual(f_res['total'], 1)

    def test_unified_scan_cycle_stats_cache_and_utils(self):
        from sessiontool import details, util
        # util 共享工具行为精确
        self.assertEqual(util.esc_html('<a "b">&'), '&lt;a &quot;b&quot;&gt;&amp;')
        self.assertEqual(util.esc_html('<a "b">&', quote=False), '&lt;a "b"&gt;&amp;')
        self.assertEqual(util.compact_line('  a\nb\rc  ', 4), 'a b')
        self.assertEqual(util.load_json_dict('{"k":1}'), {'k': 1})
        self.assertEqual(util.load_json_dict('bad json'), {})
        self.assertEqual(util.load_json_dict('[1,2]'), {})

        # scan_cycle 周期内复用单次目录扫描，周期外绝不泄漏陈旧缓存
        self.write('aaaa1111', [user('u1', None, '第一句', 1, 'aaaa1111'), asst('a1', 'u1', '回复一', 2, 'aaaa1111')])
        cat = self.open()
        src = self.app.sources
        with src.scan_cycle():
            t1 = src.transcripts_with_stat()
            s1 = src.claude_sidecars()
            self.assertEqual(len(t1), 1)
            self.assertEqual(s1, ({}, {}, {}))
        # 退出周期后新增记录应立即被单独调用看到
        self.write('bbbb2222', [user('u2', None, '第二句', 3, 'bbbb2222'), asst('a2', 'u2', '回复二', 4, 'bbbb2222')])
        self.assertEqual(len(src.transcripts_with_stat()), 2)

        # /stats 页面与 /api/stats 均走预压缩缓存并在数据变化时自动失效
        get = self.serve()
        self.assertIs(self.app.stats_response()[0], self.app.stats_response()[0])
        st1, b1, _ = get('/api/stats?days=0')
        self.assertEqual(st1, 200)
        j1 = json.loads(b1)
        self.assertEqual(j1['sessions'], 1)
        self.assertIs(self.app.figures_response('', '', 0)[0], self.app.figures_response('', '', 0)[0])
        # 强制刷新吸收新会话后，统计缓存失效并更新为 2 个会话
        st2, b2, _ = get('/api/stats?days=0&fresh=1')
        self.assertEqual(st2, 200)
        self.assertEqual(json.loads(b2)['sessions'], 2)

        # load_local_image 对不存在文件安全返回 None
        missing = os.path.join(self.root, 'does_not_exist.png')
        self.assertIsNone(details.load_local_image(src, missing))

    def test_claude_clean_prompt_preserves_prose_mentioning_command_tags(self):
        prose_cmd = '为什么日志里会出现 <command-name>clear</command-name> 这个标签？请保留完整提问。'
        prose_bash = '请分析下面这段样本：\n```xml\n<bash-input>rm -rf /tmp/x</bash-input>\n```\n为什么会触发？'
        real_bash = '<system-reminder>sys</system-reminder><bash-input>pytest -q</bash-input><bash-stdout>ok</bash-stdout>'
        self.write('p1110001', [
            user('u1', None, prose_cmd, 1, 'p1110001'),
            user('u2', 'u1', prose_bash, 2, 'p1110001'),
            user('u3', 'u2', real_bash, 3, 'p1110001'),
        ])
        _, c = self.content(self.open(), 'file_p1110001')
        self.assertEqual(self.texts(c['items'], 'user'), [prose_cmd, prose_bash, '! pytest -q'])

    def test_parallel_tools_get_unique_anchors_for_changed_files_and_search(self):
        calls = [
            {'type': 'tool_use', 'id': 'e0', 'name': 'Edit',
             'input': {'file_path': 'C:/work/proj/alpha.py', 'old_string': '1', 'new_string': 'alpha_tok'}},
            {'type': 'tool_use', 'id': 'e1', 'name': 'Edit',
             'input': {'file_path': 'C:/work/proj/beta.py', 'old_string': '2', 'new_string': 'beta_unique_tok'}},
            {'type': 'tool_use', 'id': 'e2', 'name': 'Write',
             'input': {'file_path': 'C:/work/proj/gamma.py', 'content': 'gamma_unique_tok'}},
        ]
        self.write('m9990001', [
            user('u1', None, '一次改三个文件', 1, 'm9990001'),
            asst('a1234567-0000', 'u1', calls, 2, 'm9990001'),
        ])
        cat = self.open()
        s, c = self.content(cat, 'file_m9990001')
        self.assertEqual(c['changed'], [
            ('C:/work/proj/alpha.py', 1, 'a1234567'),
            ('C:/work/proj/beta.py', 1, 'a1234567_1'),
            ('C:/work/proj/gamma.py', 1, 'a1234567_2'),
        ])
        page = render.session_page(s, c, render.ServerMode())
        for anc in ('t-a1234567', 't-a1234567_1', 't-a1234567_2'):
            self.assertIn('id="%s"' % anc, page)
            self.assertIn('href="#%s"' % anc, page)
        hits = cat.search('beta_unique_tok', tools=True)[0]['hits']
        self.assertEqual(hits[0]['anchor'], 't-a1234567_1')
        hits2 = cat.search('gamma_unique_tok', tools=True)[0]['hits']
        self.assertEqual(hits2[0]['anchor'], 't-a1234567_2')

    def test_search_descending_limit_keeps_newest_hits_and_fork_sid_attribution(self):
        # 构造超过默认 3000 上限的早期历史消息 + 最新会话与复刻会话
        old_recs = []
        prev = None
        for i in range(3020):
            uid = 'old_%04d' % i
            old_recs.append({'type': 'user', 'uuid': uid, 'parentUuid': prev,
                             'timestamp': '2025-01-01T00:%02d:%02d.000Z' % divmod(i % 3600, 60),
                             'sessionId': 'old00001', 'cwd': 'C:\\work\\proj',
                             'message': {'role': 'user', 'content': '高频词Omega 历史 %d' % i}})
            prev = uid
        self.write('old00001', old_recs)
        self.write('par00001', [
            {'type': 'user', 'uuid': 'pu1', 'parentUuid': None, 'timestamp': '2026-06-01T10:00:00.000Z',
             'sessionId': 'par00001', 'cwd': 'C:\\work\\proj',
             'message': {'role': 'user', 'content': '高频词Omega 原会话首问'}},
        ])
        self.write('frk00002', [
            {'type': 'user', 'uuid': 'pu1', 'parentUuid': None, 'timestamp': '2026-06-01T10:00:00.000Z',
             'sessionId': 'par00001', 'cwd': 'C:\\work\\proj',
             'message': {'role': 'user', 'content': '高频词Omega 原会话首问'}},
            {'type': 'user', 'uuid': 'fu2', 'parentUuid': 'pu1', 'timestamp': '2026-12-01T12:00:00.000Z',
             'sessionId': 'frk00002', 'cwd': 'C:\\work\\proj',
             'message': {'role': 'user', 'content': '高频词Omega 最新复刻提问'}},
        ])
        self.session('local_old', 'old00001', createdAt=1)
        self.session('local_par', 'par00001', createdAt=2)
        self.session('local_frk', 'frk00002', forkedFromSessionId='local_par', createdAt=3)
        cat = self.open()
        res = cat.search('高频词Omega')
        # 最新复刻会话必须排在第一位（不能被 3020 条旧历史挤出 LIMIT 3000），且复制的 pu1 只计入 local_par
        self.assertEqual(res[0]['session'].id, 'local_frk')
        by_id = {g['session'].id: g['n'] for g in res}
        self.assertEqual(by_id['local_frk'], 1)
        self.assertEqual(by_id['local_par'], 1)

    def test_zero_sql_idle_sync_online_reset_compact_merged_and_concurrent_reads(self):
        from sessiontool.index import Index
        from sessiontool.sessions import Catalog
        self.write('c1110001', [user('u1', None, '并发读测试 Alpha', 1, 'c1110001'),
                                asst('a1', 'u1', '并发回复 Alpha', 2, 'c1110001')])
        cat = self.open()
        idx = self.app.index
        # 1) _merged 不再驻留原始 'raw' JSON 字符串
        s0 = cat.sessions[0]
        merged_recs, _ = cat.merged(s0)
        self.assertTrue(all('raw' not in r for r in merged_recs))
        # 2) 稳态无文件变化时 idx.sync() 零 SQL 查询
        sql_calls = []
        idx.con().set_trace_callback(sql_calls.append)
        try:
            self.assertEqual(idx.sync(), 0)
            self.assertEqual(sql_calls, [])
        finally:
            idx.con().set_trace_callback(None)
        # 3) 另一 Index 实例执行在线 reset() + sync()（模拟后台 serve 打开连接时运行 reindex）
        other_idx = Index(self.app.sources)
        try:
            other_idx.reset()
            self.write('c2220002', [user('u2', None, '外部进程新增 Beta', 5, 'c2220002')])
            self.assertEqual(other_idx.sync(), 2)
        finally:
            other_idx.close()
        # 原进程 refresh 立即感知外部 DB 变更并热切换快照
        self.assertTrue(cat.refresh(force=True))
        self.assertEqual(len(cat.sessions), 2)
        # 4) 多线程并发读写：后台连续刷新构建快照的同时，并发搜索/读取摘要与内容零竞态异常
        errors = []
        stop = threading.Event()

        def writer():
            try:
                k = 0
                while not stop.is_set() and k < 15:
                    k += 1
                    self.write('c1110001', [user('uw_%d' % k, 'a1', '追加 %d Alpha' % k, 10 + k, 'c1110001')], mode='a')
                    try:
                        cat.refresh(force=True)
                    except Exception as exc:
                        errors.append(exc)
            finally:
                idx.close()

        def reader():
            try:
                while not stop.is_set():
                    try:
                        cat.search('Alpha')
                        cat.summaries()
                        for sess in cat.sessions:
                            cat.content(sess)
                        cat.usage_snapshot()
                    except Exception as exc:
                        errors.append(exc)
                        stop.set()
            finally:
                idx.close()

        tw = threading.Thread(target=writer)
        readers = [threading.Thread(target=reader) for _ in range(3)]
        for t in readers:
            t.start()
        tw.start()
        tw.join(timeout=10)
        stop.set()
        for t in readers:
            t.join(timeout=5)
        self.assertEqual(errors, [])

    def test_cross_timezone_timestamps_and_same_second_turn_costs(self):
        # 混合 +08:00 与 Z（UTC）：21:00+08:00 等于 13:00Z，早于 13:05Z；同时验证同秒多轮费用单调切分
        recs = [
            {'type': 'user', 'uuid': 'u1', 'parentUuid': None, 'timestamp': '2026-11-23T21:00:00+08:00',
             'sessionId': 'tz000001', 'cwd': 'C:\\work\\proj', 'message': {'role': 'user', 'content': '东八区提问'}},
            {'type': 'assistant', 'uuid': 'a1', 'parentUuid': 'u1', 'timestamp': '2026-11-23T13:01:00Z',
             'sessionId': 'tz000001', 'message': {
                 'role': 'assistant', 'id': 'm_tz1', 'model': 'claude-opus-5-5',
                 'content': [{'type': 'text', 'text': 'UTC 回复一'}],
                 'usage': {'input_tokens': 100000, 'output_tokens': 0, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}},
            # 下面两轮发生在完全相同的秒级时间戳 13:05:00Z，分别花费 $0.40 与 $0.80
            {'type': 'user', 'uuid': 'u2', 'parentUuid': 'a1', 'timestamp': '2026-11-23T13:05:00Z',
             'sessionId': 'tz000001', 'cwd': 'C:\\work\\proj', 'message': {'role': 'user', 'content': '同秒提问 A'}},
            {'type': 'assistant', 'uuid': 'a2', 'parentUuid': 'u2', 'timestamp': '2026-11-23T13:05:00Z',
             'sessionId': 'tz000001', 'message': {
                 'role': 'assistant', 'id': 'm_tz2', 'model': 'claude-opus-5-5',
                 'content': [{'type': 'text', 'text': '同秒回复 A'}],
                 'usage': {'input_tokens': 100000, 'output_tokens': 0, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}},
            {'type': 'user', 'uuid': 'u3', 'parentUuid': 'a2', 'timestamp': '2026-11-23T13:05:00Z',
             'sessionId': 'tz000001', 'cwd': 'C:\\work\\proj', 'message': {'role': 'user', 'content': '同秒提问 B'}},
            {'type': 'assistant', 'uuid': 'a3', 'parentUuid': 'u3', 'timestamp': '2026-11-23T13:05:00Z',
             'sessionId': 'tz000001', 'message': {
                 'role': 'assistant', 'id': 'm_tz3', 'model': 'claude-opus-5-5',
                 'content': [{'type': 'text', 'text': '同秒回复 B'}],
                 'usage': {'input_tokens': 200000, 'output_tokens': 0, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}},
        ]
        self.write('tz000001', recs)
        cat = self.open()
        s, c = self.content(cat, 'file_tz000001')
        self.assertEqual(self.texts(c['items'], 'user'), ['东八区提问', '同秒提问 A', '同秒提问 B'])
        self.assertEqual(self.texts(c['items'], 'asst'), ['UTC 回复一', '同秒回复 A', '同秒回复 B'])
        self.assertEqual((c['first'], c['last']), ('2026-11-23T21:00:00+08:00', '2026-11-23T13:05:00Z'))
        r = render.Renderer(render.ServerMode(), s.cwd, s.src, c['spend'])
        turns = render.split_turns(c['items'])
        costs = r._turn_costs(turns)
        self.assertAlmostEqual(costs[0], 0.4, places=6)
        self.assertAlmostEqual(costs[1], 0.4, places=6)
        self.assertAlmostEqual(costs[2], 0.8, places=6)


class Milestone2And3Test(Case):
    def test_render_formatting_markdown_export_and_claude_diffs(self):
        from sessiontool import details
        # 1) bytes_fmt / size 与 num（严格对齐前端 ST.bytes / ST.compact）
        self.assertEqual(render.bytes_fmt(0), '0 B')
        self.assertEqual(render.bytes_fmt(512), '512 B')
        self.assertEqual(render.bytes_fmt(2048), '2.0 KB')
        self.assertEqual(render.bytes_fmt(51200), '50 KB')
        self.assertEqual(render.bytes_fmt(1572864), '1.5 MB')
        self.assertEqual(render.bytes_fmt(2147483648), '2.0 GB')
        self.assertIs(render.size, render.bytes_fmt)
        self.assertEqual([render.num(x) for x in (0, 9999, 12345, 123456, 1234567, 12345678, 1234567890)],
                         ['0', '9999', '12.3k', '123k', '1.23M', '12.3M', '1.23B'])

        # 2) Claude Edit / MultiEdit / Write 结构化 Diff + 离线导出 .diff / .code + Markdown 导出补齐 think/cmd/note/notice
        calls = [
            {'type': 'tool_use', 'id': 'e1', 'name': 'Edit',
             'input': {'file_path': 'src/app.py', 'old_string': 'a = 1\nb = 2\n', 'new_string': 'a = 1\nb = 3\n', 'replace_all': True}},
            {'type': 'tool_use', 'id': 'e2', 'name': 'MultiEdit',
             'input': {'file_path': 'src/multi.py', 'edits': [
                 {'old_string': 'x = 1', 'new_string': 'x = 10'},
                 {'old_string': 'y = 2', 'new_string': 'y = 20'}]}},
            {'type': 'tool_use', 'id': 'e3', 'name': 'Write',
             'input': {'file_path': 'src/new.py', 'content': 'print("hi")\n'}},
        ]
        self.write('df110001', [
            user('u1', None, '修改代码', 1, 'df110001'),
            {'type': 'system', 'subtype': 'local_command', 'uuid': 'c1', 'parentUuid': 'u1', 'timestamp': ts(2),
             'sessionId': 'df110001', 'commandRun': {'command': '/status', 'args': '--short'},
             'content': '<local-command-stdout>clean</local-command-stdout>'},
            user('n1', 'c1', '<task-notification>后台检查完毕</task-notification>', 3, 'df110001',
                 origin={'kind': 'task-notification'}),
            asst('a1', 'n1', [{'type': 'thinking', 'thinking': '先逐个替换变量'}, *calls], 4, 'df110001'),
            user('r1', 'a1', [{'type': 'tool_result', 'tool_use_id': 'e1', 'content': 'Updated'},
                              {'type': 'tool_result', 'tool_use_id': 'e2', 'content': 'Updated'},
                              {'type': 'tool_result', 'tool_use_id': 'e3', 'content': 'Created'}], 5, 'df110001'),
            asst('e_notice', 'r1', 'Rate limit warning', 6, 'df110001', isApiErrorMessage=True),
            asst('a2', 'e_notice', '全部改好了。', 7, 'df110001'),
        ])
        cat = self.open()
        s, c = self.content(cat, 'file_df110001')
        t_edit, t_multi, t_write = [t for it in c['items'] if it['kind'] == 'tools' for t in it['tools']]
        d1 = load_tool(self.app.index, self.app.sources, t_edit['use'], t_edit['res'])
        self.assertEqual(d1['diff_keys'], ['file_path', 'old_string', 'new_string'])
        self.assertEqual((d1['diffs'][0]['path'], d1['diffs'][0]['op'], d1['diffs'][0]['added'], d1['diffs'][0]['removed']),
                         ('src/app.py', 'update', 1, 1))
        d2 = load_tool(self.app.index, self.app.sources, t_multi['use'], t_multi['res'])
        self.assertEqual((d2['diffs'][0]['added'], d2['diffs'][0]['removed']), (2, 2))
        self.assertTrue(any('片段 1/2' in ln[1] for ln in d2['diffs'][0]['lines'] if ln[0] == '@'))
        d3 = load_tool(self.app.index, self.app.sources, t_write['use'], t_write['res'])
        self.assertEqual((d3['diffs'][0]['op'], d3['diffs'][0]['added']), ('add', 1))

        # 离线导出 HTML 包含原生 .diff 结构、保留未被 diff_keys 消费的 replace_all，并用 .code 包裹 <pre>
        exported = export_html(cat, s)
        self.assertIn('<div class="diff"><div class="diff-h">', exported)
        self.assertIn('class="dl dl-del"', exported)
        self.assertIn('class="dl dl-add"', exported)
        self.assertIn('replace_all', exported)
        self.assertNotIn('>old_string<', exported)
        self.assertIn('<div class="code"><pre>Updated</pre></div>', exported)

        # Markdown 导出包含 think / cmd / note / notice，统计页包含 1 年（data-d="365"）
        md_out = export_markdown(cat, s)
        for piece in ('思考过程', '先逐个替换变量', '本地命令：`/status --short`', 'clean', '系统通知', '后台检查完毕', 'Rate limit warning'):
            self.assertIn(piece, md_out)
        self.assertIn('data-d="365">1 年</button>', render.stats_page(cat.sessions))

        # 3) 超大行数退化 O(N) diff 与 800 行截断提示 + 64MB 图片读取上限保护
        big_old = '\n'.join('line %d' % k for k in range(2500))
        big_new = '\n'.join('line %d' % (k if k != 1200 else 99999) for k in range(2500))
        diffs, _ = details.build_tool_diffs('Edit', {'file_path': 'big.py', 'old_string': big_old, 'new_string': big_new})
        self.assertEqual((diffs[0]['added'], diffs[0]['removed']), (1, 1))
        huge_new = '\n'.join('added %d' % k for k in range(950))
        capped, _ = details.build_tool_diffs('Write', {'file_path': 'huge.py', 'content': huge_new})
        self.assertEqual(len(capped[0]['lines']), details.MAX_DIFF_LINES + 1)
        self.assertIn('已省略', capped[0]['lines'][-1][1])

        img_path = os.path.join(self.proj, 'df110001', 'tool-results', 'big.png')
        os.makedirs(os.path.dirname(img_path), exist_ok=True)
        with open(img_path, 'wb') as f:
            f.write(PNG + b'0' * 128)
        orig_max = details.MAX_IMAGE
        try:
            details.MAX_IMAGE = 32
            self.assertIsNone(details.load_local_image(self.app.sources, img_path))
        finally:
            details.MAX_IMAGE = orig_max
        self.assertIsNotNone(details.load_local_image(self.app.sources, img_path))

    def test_server_security_html_404_sparse_blocks_branch_find_and_page_budget(self):
        # 构造带旧改写分支（内部含嵌套 steps/tools）+ 68 轮超长分块会话，验证服务端全套新契约
        recs = [
            user('u000', None, '首问 关键词Alpha', 1, 'sec00001'),
            asst('a000', 'u000', '首答 关键词Beta', 2, 'sec00001'),
            # 改写前的旧分支（带工具调用过程 + 最终答复，含分支独有词 BranchOnlyGhost）
            user('ub_old', 'a000', '旧分支提问 BranchOnlyGhost', 3, 'sec00001'),
            asst('ab_step', 'ub_old', [{'type': 'tool_use', 'id': 'tb1', 'name': 'Bash', 'input': {'command': 'echo 1'}}], 4, 'sec00001'),
            user('rb_step', 'ab_step', [{'type': 'tool_result', 'tool_use_id': 'tb1', 'content': '1'}], 5, 'sec00001'),
            asst('ab_end', 'rb_step', '旧分支最终答复 BranchOnlyGhost', 6, 'sec00001'),
        ]
        prev = 'a000'
        for i in range(1, 66):
            uid, aid = 'u%03d' % i, 'a%03d' % i
            recs.append(user(uid, prev, '第 %d 轮主线提问' % i, i * 2 + 10, 'sec00001'))
            recs.append(asst(aid, uid, '第 %d 轮主线答复' % i + (' 末尾标识Omega' if i == 65 else ''), i * 2 + 11, 'sec00001'))
            prev = aid
        self.write('sec00001', recs)
        self.write('sec00002', [user('x1', None, '第二个会话用于测试字节预算淘汰 ' + ('数据' * 400), 1, 'sec00002'),
                                asst('x2', 'x1', '第二个会话答复 ' + ('正文' * 400), 2, 'sec00002')])
        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        s_long, s_other = by['file_sec00001'], by['file_sec00002']
        get = self.serve()
        port = self.port

        def raw_req(method, path, body=b'', headers=None):
            con = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            con.putrequest(method, path, skip_host=True)
            hdrs = {'Host': '127.0.0.1:%d' % port}
            if headers:
                hdrs.update(headers)
            for k, v in hdrs.items():
                if v is not None:
                    con.putheader(k, v)
            con.endheaders(body)
            r = con.getresponse()
            data = r.read()
            ctype = r.getheader('Content-Type') or ''
            con.close()
            return r.status, data, ctype

        # 1) Host 大小写与 IPv6 [::1]（含无端口与带端口）兼容，非法 Host 拒绝
        for ok_host in ('LOCALHOST:%d' % port, 'LocalHost', '[::1]:%d' % port, '[::1]'):
            self.assertEqual(raw_req('GET', '/api/ping', headers={'Host': ok_host})[0], 200)
        for bad_host in ('evil.example.com', '[::1]:evil', '127.0.0.1.evil.com:%d' % port, ''):
            self.assertEqual(raw_req('GET', '/api/ping', headers={'Host': bad_host})[0], 403)

        # 2) POST Origin 校验与 Content-Length 严格边界
        valid_payload = json.dumps({'page': s_long.page, 'keys': []}).encode('utf-8')
        for ok_origin in ('http://127.0.0.1:%d' % port, 'http://LOCALHOST:%d' % port, 'http://[::1]:%d' % port):
            st_code, _, _ = raw_req('POST', '/api/blocks', valid_payload,
                                    {'Origin': ok_origin, 'Content-Length': str(len(valid_payload))})
            self.assertEqual(st_code, 200)
        for bad_origin in ('https://evil.example.com', 'null', 'file://'):
            st_code, _, _ = raw_req('POST', '/api/blocks', valid_payload,
                                    {'Origin': bad_origin, 'Content-Length': str(len(valid_payload))})
            self.assertEqual(st_code, 403)
        self.assertEqual(raw_req('POST', '/api/blocks', b'', {'Content-Length': '-5'})[0], 400)
        self.assertEqual(raw_req('POST', '/api/blocks', b'', {'Content-Length': 'not-a-number'})[0], 400)
        self.assertEqual(raw_req('POST', '/api/blocks', b'', {'Content-Length': str((1 << 20) + 1)})[0], 413)

        # 3) 非 /api/ 路由返回主题化 HTML 404（含 ← 返回全部会话），/api/ 与静态资源保持纯文本 404
        st_404, body_404, ct_404 = raw_req('GET', '/s/does_not_exist')
        self.assertEqual(st_404, 404)
        self.assertIn('text/html', ct_404)
        self.assertIn('← 返回全部会话', body_404.decode('utf-8'))
        st_api404, _, ct_api404 = raw_req('GET', '/api/info?page=does_not_exist')
        self.assertEqual(st_api404, 404)
        self.assertIn('text/plain', ct_api404)

        # 4) 稀疏分块 /api/blocks：未挂载且不在末尾 6 块内的块下发 .slot，已挂载与末尾 6 块下发完整 HTML
        v_long = self.app.view(s_long)
        self.assertTrue(v_long['chunked'])
        sparse_req = json.dumps({'page': s_long.page, 'keys': v_long['keys'][:2], 'chunked': True, 'mounted': [3, 12]}).encode('utf-8')
        st_sp, body_sp, _ = raw_req('POST', '/api/blocks', sparse_req, {'Content-Length': str(len(sparse_req))})
        self.assertEqual(st_sp, 200)
        j_sp = json.loads(body_sp)
        self.assertTrue(j_sp.get('sparse'))
        self.assertEqual(j_sp['start'], 2)
        self.assertEqual(len(j_sp['blocks']), len(v_long['blocks']) - 2)
        # bi=3 (offset 1) 与 bi=12 (offset 10) 以及末尾 6 块是完整块，其余中间如 bi=5 (offset 3) 是轻量 .slot
        self.assertNotIn('class="slot"', j_sp['blocks'][3 - 2])
        self.assertNotIn('class="slot"', j_sp['blocks'][12 - 2])
        self.assertTrue(j_sp['blocks'][5 - 2].startswith('<div class="slot"'))
        self.assertTrue(all(not b.startswith('<div class="slot"') for b in j_sp['blocks'][-6:]))

        # 5) /api/find：result 视图彻底剔除嵌套 <details class="fold branch">，且多词搜索严格要求同块全命中（不退化为 any）
        f_branch_res = json.loads(get('/api/find?page=%s&q=BranchOnlyGhost&view=result' % s_long.page)[1])
        f_branch_full = json.loads(get('/api/find?page=%s&q=BranchOnlyGhost&view=full' % s_long.page)[1])
        self.assertEqual(f_branch_res['total'], 0)
        self.assertEqual(f_branch_full['total'], 1)
        f_multi_hit = json.loads(get('/api/find?page=' + s_long.page
                                     + '&q=%E5%85%B3%E9%94%AE%E8%AF%8DAlpha+%E5%85%B3%E9%94%AE%E8%AF%8DBeta&view=result')[1])
        f_multi_miss = json.loads(get('/api/find?page=' + s_long.page
                                      + '&q=%E5%85%B3%E9%94%AE%E8%AF%8DAlpha+%E6%9C%AB%E5%B0%BE%E6%A0%87%E8%AF%86Omega&view=result')[1])
        self.assertEqual(f_multi_hit['total'], 1)
        self.assertEqual(f_multi_miss['total'], 0)

        # 6) App.pages 字节软上限自动淘汰旧缓存页
        self.app.pages.clear()
        self.app.page_budget = 1024  # 设为 1KB，强制每次只保留最新一页
        self.app.session_response(s_long)
        self.assertIn(s_long.id, self.app.pages)
        self.app.session_response(s_other)
        self.assertIn(s_other.id, self.app.pages)
        self.assertNotIn(s_long.id, self.app.pages)

    def test_cli_list_cjk_alignment_filters_and_online_reindex(self):
        import contextlib
        import io
        from sessiontool import __main__ as cli_mod

        # 写入一个 Claude 会话和一个 Codex 会话，带中文项目名验证东亚字符列宽对齐
        zh_proj = os.path.join(self.root, 'C--work-中文项目')
        os.makedirs(zh_proj, exist_ok=True)
        with open(os.path.join(zh_proj, 'aaaa1111.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps({'type': 'user', 'uuid': 'u1', 'parentUuid': None, 'timestamp': ts(1), 'sessionId': 'aaaa1111',
                                'cwd': 'C:\\work\\中文项目', 'message': {'role': 'user', 'content': '中文列宽测试'}}) + '\n')
        self.write('bbbb2222', [user('u2', None, '英文项目测试', 5, 'bbbb2222')])
        home_dir = os.path.join(self.tmp.name, 'home')
        codex_dir = os.path.join(self.tmp.name, 'codex')
        gemini_dir = os.path.join(self.tmp.name, 'gemini')
        base_args = ['--root', self.root, '--codex', codex_dir, '--gemini', gemini_dir, '--home', home_dir]

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli_mod.main(base_args + ['list', '--src', 'claude'])
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip() and not ln.startswith(('首次运行', '  ['))]
        self.assertEqual(len(lines), 2)
        # 标题起始处的显示列宽在中文项目行与英文项目行必须完全一致，且小文件显示 B / KB 而非 0.0 MB
        col_starts = [sum(cli_mod._char_width(ch) for ch in ln[:ln.index(t)])
                      for ln, t in zip(lines, ('英文项目测试', '中文列宽测试'))]
        self.assertEqual(col_starts[0], col_starts[1])
        self.assertTrue(all('0.0 MB' not in ln for ln in lines))

        # -n / --limit 限制输出条数
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            cli_mod.main(base_args + ['list', '-n', '1'])
        lines2 = [ln for ln in buf2.getvalue().splitlines() if ln.strip() and not ln.startswith(('首次运行', '  ['))]
        self.assertEqual(len(lines2), 1)

        # 模拟后台 serve 持有打开的 SQLite 连接时执行在线 reindex（Windows 下不得触发 WinError 32）
        cat = self.open()
        _ = self.app.index.con().execute('SELECT COUNT(*) FROM files').fetchone()
        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            cli_mod.main(base_args + ['reindex'])
        self.assertIn('索引已重建：2 个会话', buf3.getvalue())
        cat.refresh(force=True)
        self.assertEqual(len(cat.sessions), 2)
        self.assertTrue(all(cat.content(s)['n_user'] == 1 for s in cat.sessions))

        # 三个目录全不存在时，退出消息完整列出 Claude / Codex / Gemini 三个检查路径
        none_dir = os.path.join(self.tmp.name, 'missing_dir')
        with self.assertRaises(SystemExit) as cm:
            cli_mod.main(['--root', none_dir + '_c', '--codex', none_dir + '_x', '--gemini', none_dir + '_g',
                          '--home', os.path.join(self.tmp.name, 'empty_home'), 'list'])
        msg = str(cm.exception)
        self.assertIn('Claude', msg)
        self.assertIn('Codex', msg)
        self.assertIn('Gemini', msg)

    def test_bulk_cold_sync_byte_preskip_fts_triggers_and_claude_workspace_primitives(self):
        from sessiontool import index as index_mod

        hook = lambda uuid, parent, n: {'type': 'system', 'subtype': 'stop_hook_summary', 'uuid': uuid, 'parentUuid': parent,
                                        'timestamp': ts(n), 'sessionId': 'bulk0001'}
        big_blob = {'type': 'api-request-blob', 'payload': 'X' * 4096}
        big_snap = {'type': 'file-history-snapshot', 'files': {'a.py': 'Y' * 4096}}
        # 1) Claude 会话：混入超 512B 无 uuid 快照行（测试 skip_line_bytes）+ 带 uuid 的 hook 分叉连接行（不得误跳！）
        #    + TaskCreate / TaskUpdate 计划清单 + WebSearch / WebFetch 来源 + Agent(spawn) vs SendMessage(peer)
        t_uses = [
            {'type': 'tool_use', 'id': 'tc1', 'name': 'TaskCreate', 'input': {'subject': '完成架构审计'}},
            {'type': 'tool_use', 'id': 'tc2', 'name': 'TaskCreate', 'input': {'subject': '实现批量冷建'}},
            {'type': 'tool_use', 'id': 'tc3', 'name': 'TaskCreate', 'input': {'subject': '废弃临时项'}},
            {'type': 'tool_use', 'id': 'tu1', 'name': 'TaskUpdate', 'input': {'taskId': '1', 'status': 'completed'}},
            {'type': 'tool_use', 'id': 'tu2', 'name': 'TaskUpdate', 'input': {'taskId': '2', 'status': 'in_progress'}},
            {'type': 'tool_use', 'id': 'tu3', 'name': 'TaskUpdate', 'input': {'taskId': '3', 'status': 'deleted'}},
            {'type': 'tool_use', 'id': 'ws1', 'name': 'WebSearch', 'input': {'query': 'sqlite fts5 trigram rebuild', 'allowed_domains': ['sqlite.org']}},
            {'type': 'tool_use', 'id': 'wf1', 'name': 'WebFetch', 'input': {'url': 'https://www.sqlite.org/fts5.html', 'prompt': 'FTS5 external content'}},
            {'type': 'tool_use', 'id': 'ed1', 'name': 'Edit', 'input': {'file_path': 'C:/work/proj/src/engine.py', 'old_string': '1', 'new_string': '2' + ('Z' * 5000)}},
            {'type': 'tool_use', 'id': 'ag1', 'name': 'Agent', 'input': {'description': '后端专家', 'prompt': '实现冷构建'}},
            {'type': 'tool_use', 'id': 'ag2', 'name': 'Agent', 'input': {'description': '审稿专家', 'prompt': '交叉审查'}},
        ]
        self.write('bulk0001', [
            big_blob,
            user('u1', None, '启动全量改造 BulkColdKeyword', 1, 'bulk0001'),
            asst('a1', 'u1', '收到', 2, 'bulk0001'),
            hook('hk1', 'a1', 3),
            big_snap,
            user('u_old', 'hk1', '挂在 hook 上的旧分支提问', 4, 'bulk0001'),
            asst('a_old', 'u_old', '旧分支回答', 5, 'bulk0001'),
            user('u2', 'a1', '直接挂在 a1 上的新分支提问', 6, 'bulk0001'),
            asst('a2', 'u2', t_uses, 7, 'bulk0001'),
            user('r_tc1', 'a2', [{'type': 'tool_result', 'tool_use_id': 'tc1', 'content': 'Task #1 created'}], 8, 'bulk0001'),
            user('r_tc2', 'r_tc1', [{'type': 'tool_result', 'tool_use_id': 'tc2', 'content': 'Task #2 created'}], 8, 'bulk0001'),
            user('r_tc3', 'r_tc2', [{'type': 'tool_result', 'tool_use_id': 'tc3', 'content': 'Task #3 created'}], 8, 'bulk0001'),
            user('r_ag1', 'r_tc3', [{'type': 'tool_result', 'tool_use_id': 'ag1', 'content': 'done 1'}], 9, 'bulk0001',
                 toolUseResult={'agentId': 'subA'}),
            user('r_ag2', 'r_ag1', [{'type': 'tool_result', 'tool_use_id': 'ag2', 'content': 'done 2'}], 9, 'bulk0001',
                 toolUseResult={'agentId': 'subB'}),
            asst('a3', 'r_ag2', '全部就绪', 10, 'bulk0001'),
        ])
        sub_dir = os.path.join(self.proj, 'bulk0001', 'subagents')
        os.makedirs(sub_dir, exist_ok=True)
        # subA 给对等伙伴 subB 发 SendMessage（peer 边，不得误标为 subA 的下级子代理！）
        with open(os.path.join(sub_dir, 'agent-subA.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                {'type': 'agent-name', 'agentName': '后端专家'},
                user('sa1', None, '实现冷构建', 7, 'bulk0001', isSidechain=True),
                asst('sa2', 'sa1', [{'type': 'tool_use', 'id': 'sm1', 'name': 'SendMessage',
                                     'input': {'to': '审稿专家', 'summary': '请审阅冷建补丁'}}], 8, 'bulk0001', isSidechain=True),
                asst('sa3', 'sa2', '后端完工', 9, 'bulk0001', isSidechain=True),
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        with open(os.path.join(sub_dir, 'agent-subB.jsonl'), 'w', encoding='utf-8', newline='\n') as f:
            for r in (
                {'type': 'agent-name', 'agentName': '审稿专家'},
                user('sb1', None, '交叉审查', 7, 'bulk0001', isSidechain=True),
                asst('sb2', 'sb1', '审查通过', 9, 'bulk0001', isSidechain=True),
            ):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        self.write('bulk0002', [
            user('x1', None, '第二个文件 TodoWrite 测试', 1, 'bulk0002'),
            asst('x2', 'x1', [{'type': 'tool_use', 'id': 'td1', 'name': 'TodoWrite', 'input': {'todos': [
                {'content': '步骤甲', 'status': 'completed'},
                {'content': '步骤乙', 'status': 'pending'},
            ]}}], 2, 'bulk0002'),
        ])

        old_min_f, old_min_b = index_mod.BULK_MIN_FILES, index_mod.BULK_MIN_BYTES
        index_mod.BULK_MIN_FILES, index_mod.BULK_MIN_BYTES = 2, 0
        try:
            cat = self.open()
        finally:
            index_mod.BULK_MIN_FILES, index_mod.BULK_MIN_BYTES = old_min_f, old_min_b

        # 验证 PRAGMA synchronous 已安全恢复为 NORMAL (1)
        sync_mode = self.app.index.con().execute('PRAGMA synchronous').fetchone()[0]
        self.assertEqual(sync_mode, 1)

        by = {s.id: s for s in cat.sessions}
        s1, c1 = by['file_bulk0001'], cat.content(by['file_bulk0001'])
        # 带 uuid 的 hook 分叉连接未被字节预跳破坏
        self.assertEqual(c1['n_branch'], 1)
        self.assertEqual(self.texts(c1['items'], 'user'), ['启动全量改造 BulkColdKeyword', '直接挂在 a1 上的新分支提问'])

        # 批量冷建后 FTS5 检索与 tool_search_text 工具检索均可命中
        self.assertEqual(len(cat.search('BulkColdKeyword')), 1)
        self.assertEqual(len(cat.search('engine.py', tools=True)), 1)

        # 批量冷建之后执行增量追加：FTS5 触发器 search_text_ai 必须自动生效
        self.write('bulk0002', [asst('x3', 'x2', '增量触发器命中 IncrementalTriggerHit', 3, 'bulk0002')], mode='a')
        self.assertTrue(cat.refresh(force=True))
        self.assertEqual(len(cat.search('IncrementalTriggerHit')), 1)

        # 验证 info 新增契约：plan（TaskCreate+TaskUpdate 含 deleted 剔除）、web_sources、changed、collab_summary
        by = {s.id: s for s in cat.sessions}
        info1 = cat.info(by['file_bulk0001'])
        self.assertEqual(info1['plan'], {
            'title': '任务进度', 'done': 1, 'total': 2,
            'items': [{'title': '完成架构审计', 'status': 'done'}, {'title': '实现批量冷建', 'status': 'in_progress'}],
        })
        self.assertEqual([(w['kind'], w['domain']) for w in info1['web_sources']],
                         [('search', 'sqlite.org'), ('fetch', 'sqlite.org')])
        self.assertTrue(all(w['anchor'].startswith('t-') for w in info1['web_sources']))
        self.assertEqual([(ch['name'], ch['folder'], ch['count']) for ch in info1['changed']],
                         [('engine.py', 'src', 1)])
        self.assertTrue(info1['changed'][0]['anchor'].startswith('t-'))
        self.assertEqual(info1['collab_summary']['members'], 3)

        info2 = cat.info(by['file_bulk0002'])
        self.assertEqual(info2['plan']['done'], 1)
        self.assertEqual(info2['plan']['total'], 2)

        # 验证 subA 的 /api/agent 严格区分 subagents（空）与 peers（含 subB 审稿专家，发 1 收 0）
        get = self.serve()
        ag_a = json.loads(get('/api/agent?id=subA')[1])
        self.assertEqual(ag_a['subagents'], [])
        self.assertEqual([(p['id'], p['name'], p['sent'], p['recv'], p['total']) for p in ag_a['peers']],
                         [('subB', '审稿专家', 1, 0, 1)])
        collab1 = json.loads(get('/api/collab?page=' + by['file_bulk0001'].page)[1])
        self.assertIn({'from': 'subA', 'to': 'subB', 'kind': 'peer', 'count': 1}, collab1['edges'])

    def test_fts_detail_none_precision_and_decoupled_fast_info(self):
        # 验证 SCHEMA 20 FTS5 detail='none' + 等距 3-gram 采样 + LIKE 精确复核（零假阴性与零 3-gram 乱序假阳性）
        self.write('fts00001', [
            user('u1', None, '排查 SQLite FTS5 detail=none 在 C:\\work\\proj\\db_engine.py 里的 "phrase" 边界与 100% 召回率', 1, 'fts00001'),
            asst('a1', 'u1', [
                {'type': 'text', 'text': '包含 alpha_token 与 beta_token 两段独立标记，以及跨语言混合检索验证。'},
                {'type': 'tool_use', 'id': 'tu1', 'name': 'Bash', 'input': {'command': 'pytest tests/test_fts_gram_precision.py -q'}},
            ], 2, 'fts00001'),
            user('r1', 'a1', [{'type': 'tool_result', 'tool_use_id': 'tu1', 'content': 'tool_output_unique_marker_98765 passed'}], 3, 'fts00001'),
        ])
        sub_dir = os.path.join(self.root, 'proj', 'fts00001', 'subagents')
        os.makedirs(sub_dir, exist_ok=True)
        for aid in ('fastSub1', 'fastSub2'):
            with open(os.path.join(sub_dir, 'agent-%s.jsonl' % aid), 'w', encoding='utf-8') as f:
                for row in [user('su1', None, '子任务 ' + aid, 2, 'fts00001'), asst('sa1', 'su1', '完成 ' + aid, 3, 'fts00001')]:
                    f.write(json.dumps(row, ensure_ascii=False) + '\n')

        cat = self.open()
        # 长英文词、中文短语、反斜杠路径、双引号、百分号通配符均精确命中
        for q in ('SQLite FTS5 detail=none', 'C:\\work\\proj\\db_engine.py', '"phrase"', '100% 召回率', '跨语言混合检索验证', '排查'):
            hits = cat.search(q)
            self.assertEqual([g['session'].id for g in hits], ['file_fts00001'], msg=q)
        # 单一连续词内的 3-gram 乱序/跨段拼接假阳性（detail=none 无位置信息，但全部采样 3-gram 都在该行出现）必须被 LIKE 拦截为 0 命中
        self.assertEqual(cat.search('alp_token'), [])
        self.assertEqual(cat.search('alpha_token_nonexistent_tail'), [])
        # 工具输入与输出仅在 tools=True 时命中
        self.assertEqual(cat.search('tool_output_unique_marker_98765', tools=False), [])
        self.assertEqual([g['session'].id for g in cat.search('tool_output_unique_marker_98765', tools=True)], ['file_fts00001'])
        self.assertEqual([g['session'].id for g in cat.search('test_fts_gram_precision.py', tools=True)], ['file_fts00001'])

        # 验证 info(s) 与 _collab_bundle 解耦：调用 info(s) 不触发重型 _collab 缓存构建，但子代理列表与概览立即可用
        s = cat.sessions[0]
        cat._collab.clear()
        info = cat.info(s)
        self.assertIsNone(cat._collab.get(s.id))
        self.assertEqual(len(info['subagents']), 2)
        self.assertEqual(info['collab_summary']['members'], 3)
        cb = cat.collab(s)
        self.assertIsNotNone(cat._collab.get(s.id))
        self.assertEqual(len(cb['members']), 3)

    def test_ccd_update_plan_content_items_1based_indices_and_advance_true(self):
        # 1) 真实 Claude Desktop mcp__ccd_turn__update_plan 完整推进序列：
        #    items[].content + done:[1,2]/start:3 + 并行 start:4 + done:[3,4] + advance:True（含越界序号容错）
        self.write('plan0001', [
            user('u1', None, '执行多步重构计划', 1, 'plan0001'),
            asst('a1', 'u1', [
                {'type': 'tool_use', 'id': 'p1', 'name': 'mcp__ccd_turn__update_plan', 'input': {
                    'scope': '索引器重构',
                    'items': [
                        {'content': '审计现有表结构', 'status': 'in_progress'},
                        {'content': '设计紧凑编码', 'status': 'pending'},
                        {'content': '实现并行解析', 'status': 'pending'},
                        {'content': '编写契约测试', 'status': 'pending'},
                        {'content': '压测冷启动耗时', 'status': 'pending'},
                        {'content': '更新文档说明', 'status': 'pending'},
                    ],
                }},
                {'type': 'tool_use', 'id': 'p2', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'done': [1, 2], 'start': 3}},
                {'type': 'tool_use', 'id': 'p3', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'start': 4}},
                {'type': 'tool_use', 'id': 'p4', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'done': '[3, 4]', 'start': '5'}},
                {'type': 'tool_use', 'id': 'p5', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'advance': True}},
                {'type': 'tool_use', 'id': 'p6', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'done': [99]}},
            ], 2, 'plan0001'),
        ])
        # 2) 无前置 items 的残缺片段：孤立数字序号与 advance:True 绝不生成 "1"/"2"/"True" 脏标题
        self.write('plan0002', [
            user('u1', None, '中途接续无初始 items', 1, 'plan0002'),
            asst('a1', 'u1', [
                {'type': 'tool_use', 'id': 'q1', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'done': [1, 2], 'start': 3}},
                {'type': 'tool_use', 'id': 'q2', 'name': 'mcp__ccd_turn__update_plan',
                 'input': {'advance': True}},
            ], 2, 'plan0002'),
        ])

        cat = self.open()
        by = {s.id: s for s in cat.sessions}
        c1 = cat.content(by['file_plan0001'])
        hints = [t['hint'] for it in c1['items'] if it['kind'] == 'tools' for t in it['tools']]
        self.assertEqual(hints, [
            '索引器重构',
            '完成 #1, #2 · 开始 #3',
            '开始 #4',
            '完成 #3, #4 · 开始 #5',
            '推进下一步',
            '完成 #99',
        ])
        info1 = cat.info(by['file_plan0001'])
        self.assertEqual(info1['plan'], {
            'title': '索引器重构',
            'done': 5,
            'total': 6,
            'items': [
                {'title': '审计现有表结构', 'status': 'done'},
                {'title': '设计紧凑编码', 'status': 'done'},
                {'title': '实现并行解析', 'status': 'done'},
                {'title': '编写契约测试', 'status': 'done'},
                {'title': '压测冷启动耗时', 'status': 'done'},
                {'title': '更新文档说明', 'status': 'in_progress'},
            ],
        })
        info2 = cat.info(by['file_plan0002'])
        self.assertIsNone(info2['plan'])


class MarkdownTest(unittest.TestCase):
    def test_html_in_messages_is_escaped(self):
        out = render.md('<script>alert(1)</script> **粗** `a<b` [x](javascript:alert(1)) [ok](https://example.com/?a=1&b=2)')
        self.assertNotIn('<script>', out)
        self.assertNotIn('href="javascript', out)
        self.assertIn('<strong>粗</strong>', out)
        self.assertIn('<code>a&lt;b</code>', out)
        self.assertIn('href="https://example.com/?a=1&amp;b=2"', out)

    def test_blocks(self):
        out = render.md('## 标题\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n1. 一\n2. 二\n\n```\n<pre>\n```\n> 引用')
        for part in ('<h4>标题</h4>', '<td>2</td>', '<ol start="1">', '&lt;pre&gt;', '<blockquote>'):
            self.assertIn(part, out)

    def test_dynamic_fences_diff_coloring_gfm_tasks_strikethrough_links_and_table_align(self):
        doc = '\n'.join([
            '````markdown',
            '内层 ```python 代码块原样保留',
            '````',
            '',
            '~~~diff',
            '--- a/foo.py',
            '+++ b/foo.py',
            '@@ -1,2 +1,2 @@',
            '-old_val',
            '+new_val',
            '~~~',
            '',
            '行内多反引号 ``a ` b`` 与 ~~删除线~~ 以及含星号链接 [文档](https://example.com/a*b*c)',
            '',
            '- [x] 已完成任务',
            '- [ ] 待办任务',
            '',
            '| 左 | 中 | 右 |',
            '|:---|:---:|---:|',
            '| L | C | R |',
        ])
        out = render.md(doc)
        self.assertIn('内层 ```python 代码块原样保留', out)
        self.assertIn('<span class="dl-hunk">@@ -1,2 +1,2 @@</span>', out)
        self.assertIn('<span class="dl-del">-old_val</span>', out)
        self.assertIn('<span class="dl-add">+new_val</span>', out)
        self.assertNotIn('<span class="dl-del">--- a/foo.py</span>', out)
        self.assertNotIn('<span class="dl-add">+++ b/foo.py</span>', out)
        self.assertIn('<code>a ` b</code>', out)
        self.assertIn('<del>删除线</del>', out)
        self.assertIn('href="https://example.com/a*b*c"', out)
        self.assertIn('<li class="task"><input type="checkbox" disabled checked> 已完成任务</li>', out)
        self.assertIn('<li class="task"><input type="checkbox" disabled> 待办任务</li>', out)
        self.assertIn('<th style="text-align:center">中</th>', out)
        self.assertIn('<td style="text-align:right">R</td>', out)


if __name__ == '__main__':
    unittest.main()
