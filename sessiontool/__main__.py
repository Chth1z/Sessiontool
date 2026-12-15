"""命令行入口：python -m sessiontool [serve|list|export|reindex]"""
import argparse
import json
import os
import sqlite3
import sys
import threading
import unicodedata
import urllib.request
import webbrowser

from . import __version__
from .export import export_to
from .index import Index
from .providers import PROVIDER_KEYS
from .render import bytes_fmt, fmt, money
from .server import App, make_server
from .sources import Sources

DEFAULT_PORT = 7707


def progress(i, n, path, size):
    print('  [%d/%d] 读取 %s（%.1f MB）' % (i, n, os.path.basename(path)[:8], size / 1048576), flush=True)


def _char_width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1


def _fit_col(s, width, right=False):
    """按终端显示宽度截断并补齐空格，使中英文混排的列严格垂直对齐。"""
    s = (s or '').replace('\r', ' ').replace('\n', ' ')
    out, used = [], 0
    for ch in s:
        w = _char_width(ch)
        if used + w > width:
            break
        out.append(ch)
        used += w
    txt = ''.join(out)
    pad = ' ' * max(0, width - used)
    return (pad + txt) if right else (txt + pad)


def open_app(args):
    app = App(Sources(root=args.root, home=args.home, codex=args.codex, gemini=args.gemini))
    if not (os.path.isdir(app.sources.root) or os.path.isdir(app.sources.codex) or app.sources.gemini_dirs()):
        app.index.close_all()
        sys.exit('找不到任何会话记录目录（已检查 Claude：%s，Codex：%s，Gemini：%s）'
                 % (app.sources.root, app.sources.codex, app.sources.gemini))
    if not app.index.files():
        print('首次运行，正在建立索引（记录越多越久，之后只读新增内容）…')
    app.catalog.refresh(progress, force=True)
    return app


def running(port):
    try:
        with urllib.request.urlopen('http://127.0.0.1:%d/api/ping' % port, timeout=0.5) as r:
            return json.load(r).get('app') == 'sessiontool'
    except (OSError, ValueError):
        return False


def cmd_serve(args):
    httpd = None
    for port in range(args.port, args.port + 20):
        url = 'http://127.0.0.1:%d/' % port
        if running(port):
            print('已经在运行：%s' % url)
            if not args.no_browser:
                webbrowser.open(url)
            return
        try:
            httpd = make_server(None, port)
            break
        except OSError:
            continue
    if httpd is None:
        sys.exit('端口 %d 起的 20 个端口都被占用，请用 --port 指定别的端口。' % args.port)
    httpd.app = open_app(args)
    threading.Thread(target=httpd.app.watch, daemon=True).start()     # 每秒看一眼磁盘，开着的页面实时更新
    print('Sessiontool %s：%s 个会话 → %s' % (__version__, len(httpd.app.catalog.sessions), url))
    print('保持此窗口打开；按 Ctrl+C 或直接关闭窗口即停止。')
    if not args.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止。')


def cmd_list(args):
    app = open_app(args)
    try:
        entries = app.entries()
        if getattr(args, 'src', None):
            entries = [e for e in entries if e[0].src == args.src]
        limit = getattr(args, 'limit', 0) or 0
        if limit > 0:
            entries = entries[:limit]
        for s, c, depth, _ in entries:
            flags = ''.join(t for t, on in (('[复刻]', s.parent), ('[归档]', s.archived)) if on)
            who = (app.catalog.account(s) or {}).get('name', '')
            tail = (' ' + flags) if flags else ''
            print('%-10s %-6s %-16s  %4d 问  %9s  %9s  %s %s %s%s%s' % (
                s.page, s.src, fmt(c['last']), c['n_user'], bytes_fmt(s.size), money(c['usage']['cost']),
                _fit_col(who, 14), _fit_col(s.proj, 14), '  ' * depth, c['title'], tail))
    finally:
        app.index.close_all()


def cmd_export(args):
    app = open_app(args)
    try:
        cat = app.catalog
        if args.all:
            targets = cat.sessions
        else:
            if not args.session:
                sys.exit('请给出会话编号或标题片段，或者用 --all 导出全部。')
            targets = cat.find(args.session)
            if not targets:
                sys.exit('没有匹配「%s」的会话，用 list 查看全部。' % args.session)
            if len(targets) > 1:
                print('匹配到多个会话，请用编号指定：')
                for s in targets:
                    print('  %-10s %s' % (s.page, cat.summary(s)['title']))
                sys.exit(1)
        for s in targets:
            print(export_to(cat, s, args.out, args.format, args.images))
    finally:
        app.index.close_all()


def cmd_reindex(args):
    sources = Sources(root=args.root, home=args.home, codex=args.codex, gemini=args.gemini)
    db_path = os.path.join(sources.home, 'index.db')
    if os.path.exists(db_path):
        idx = None
        try:
            idx = Index(sources)
            idx.reset()
        except sqlite3.DatabaseError:
            if idx is not None:
                idx.close_all()
                idx = None
            for name in ('index.db', 'index.db-wal', 'index.db-shm'):
                path = os.path.join(sources.home, name)
                if os.path.exists(path):
                    os.remove(path)
        finally:
            if idx is not None:
                idx.close_all()
    app = open_app(args)
    try:
        print('索引已重建：%d 个会话。' % len(app.catalog.sessions))
    finally:
        app.index.close_all()


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    ap = argparse.ArgumentParser(prog='sessiontool', description='在本机完整查看 Claude 桌面应用、Claude Code、Codex 和 Gemini 的会话记录，统计用量和费用')
    ap.add_argument('--version', action='version', version=__version__)
    ap.add_argument('--root', help='会话记录目录（默认 ~/.claude/projects）')
    ap.add_argument('--codex', help='Codex 的数据目录（默认 ~/.codex，或环境变量 CODEX_HOME）')
    ap.add_argument('--gemini', help='Gemini（Antigravity）的数据目录（默认 ~/.gemini，或环境变量 GEMINI_HOME）')
    ap.add_argument('--home', help='索引存放的文件夹（默认 ~/.sessiontool）')
    sub = ap.add_subparsers(dest='cmd')
    p = sub.add_parser('serve', help='启动本地网页并打开浏览器（默认）')
    p.add_argument('--port', type=int, default=DEFAULT_PORT)
    p.add_argument('--no-browser', action='store_true', help='不自动打开浏览器')
    p = sub.add_parser('list', help='列出全部会话')
    p.add_argument('--src', choices=PROVIDER_KEYS, help='只列出指定来源（claude / codex / gemini）')
    p.add_argument('-n', '--limit', type=int, default=0, help='最多列出前 N 条会话')
    p = sub.add_parser('export', help='把会话导出成单个 HTML 或 Markdown 文件')
    p.add_argument('session', nargs='?', help='会话编号（list 的第一列）或标题片段')
    p.add_argument('--all', action='store_true', help='导出全部会话')
    p.add_argument('-f', '--format', choices=('html', 'md'), default='html')
    p.add_argument('-o', '--out', default='export', help='输出文件夹（默认 ./export）')
    p.add_argument('--images', action='store_true', help='HTML 里内嵌工具截图（文件会很大）')
    sub.add_parser('reindex', help='删除索引并重建')
    args = ap.parse_args(argv)
    if not args.cmd:
        args.cmd, args.port, args.no_browser = 'serve', DEFAULT_PORT, False
    {'serve': cmd_serve, 'list': cmd_list, 'export': cmd_export, 'reindex': cmd_reindex}[args.cmd](args)


if __name__ == '__main__':
    main()
