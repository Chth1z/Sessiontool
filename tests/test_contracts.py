"""自动化前端与前后端契约门禁：JS 语法检查、SVG 图标完整度、PROVIDERS ↔ ST.SRC 一致性。"""
import os
import re
import shutil
import subprocess
import unittest

from sessiontool import providers, render

STATIC_DIR = os.path.join(os.path.dirname(render.__file__), 'static')


class ContractTest(unittest.TestCase):
    def test_all_static_js_pass_node_syntax_check(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node not available in PATH')
        js_files = sorted(f for f in os.listdir(STATIC_DIR) if f.endswith('.js'))
        self.assertGreaterEqual(len(js_files), 6)
        for name in js_files:
            path = os.path.join(STATIC_DIR, name)
            res = subprocess.run([node, '--check', path], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, '%s syntax error:\n%s' % (name, res.stderr))

    def test_svg_icon_symbols_are_defined_and_used(self):
        defined = set(render.ICONS)
        used = set()
        # 扫描 render.py / export.py 中的 icon/ibutton/#i-name 与全部 static/*.js 中的 icon/ibtn/#i-name
        from sessiontool import export
        for mod in (render, export):
            with open(mod.__file__, encoding='utf-8') as f:
                rtxt = f.read()
            used.update(re.findall(r"(?:svg_icon|icon|ibutton)\(\s*['\"]([a-z0-9-]+)['\"]", rtxt))
            used.update(re.findall(r'#i-([a-z0-9-]+)', rtxt))
        for name in os.listdir(STATIC_DIR):
            if not name.endswith('.js'):
                continue
            with open(os.path.join(STATIC_DIR, name), encoding='utf-8') as f:
                jtxt = f.read()
            used.update(re.findall(r"(?:icon|ibtn)\(\s*['\"]([a-z0-9-]+)['\"]", jtxt))
            used.update(re.findall(r'#i-([a-z0-9-]+)', jtxt))
            for m in re.findall(r"THEMES\s*=\s*\[(.*?)\];", jtxt, re.S):
                used.update(re.findall(r",\s*'([a-z0-9-]+)'\s*,", m))
        # 所有引用的图标必须存在定义，且不应有完全孤立的死图标
        missing = used - defined
        unused = defined - used
        self.assertEqual(missing, set(), 'Undefined SVG icon references: %s' % sorted(missing))
        self.assertEqual(unused, set(), 'Unused dead SVG icons in render.ICONS: %s' % sorted(unused))

    def test_frontend_src_matches_backend_providers(self):
        with open(os.path.join(STATIC_DIR, 'core.js'), encoding='utf-8') as f:
            core = f.read()
        m = re.search(r'const SRC\s*=\s*\{(.*?)\n  \};', core, re.S)
        self.assertIsNotNone(m, 'SRC table not found in core.js')
        block = m.group(1)
        for key, prov in providers.PROVIDERS.items():
            entry = re.search(r'\b%s:\s*\{(.*?)\}' % re.escape(key), block, re.S)
            self.assertIsNotNone(entry, 'Missing provider %s in core.js ST.SRC' % key)
            eb = entry.group(1)
            self.assertIn("name: '%s'" % prov.name, eb)
            self.assertIn("attr: '%s'" % prov.attr, eb)
            self.assertIn("cls: '%s'" % prov.cls, eb)

    def test_stats_ranges_match_server(self):
        from sessiontool import server
        page = render.stats_page([])
        ui_ranges = [int(x) for x in re.findall(r'data-d="(\d+)"', page)]
        self.assertEqual(set(ui_ranges), set(server.RANGES))
