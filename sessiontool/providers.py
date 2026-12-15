"""多来源适配器注册表（Claude / Codex / Gemini 的单一事实来源）。

集中维护各来源的显示名、头像字母、样式类、数据属性名、恢复命令前缀、编辑类工具名与解析模块。
"""
import dataclasses

from . import claude, codex, gemini


@dataclasses.dataclass(frozen=True)
class Provider:
    key: str
    name: str
    initial: str
    cls: str
    attr: str
    resume_prefix: str
    edit_tools: tuple
    has_branches: bool
    module: object

    def file_cli(self, path):
        return self.module.file_cli(path)

    def is_agent_file(self, path):
        fn = getattr(self.module, 'is_agent_file', None)
        return fn(path) if fn else False

    def clean_prompt(self, text):
        fn = getattr(self.module, 'clean_prompt', None)
        return fn(text) if fn else (text.strip() if text else '')

    def load_extra(self, path):
        fn = getattr(self.module, 'load_extra', None)
        return fn(path) if fn else None

    def content(self, d):
        return self.module.content(d)


PROVIDERS = {
    'claude': Provider('claude', 'Claude', 'C', '', 'c', 'claude --resume ', claude.EDIT_TOOLS, True, claude),
    'codex': Provider('codex', 'Codex', 'X', 'cx', 'x', 'codex resume ', codex.EDIT_TOOLS, False, codex),
    'gemini': Provider('gemini', 'Gemini', 'G', 'gm', 'g', 'agy --conversation ', gemini.EDIT_TOOLS, False, gemini),
}
PROVIDER_KEYS = tuple(PROVIDERS)
EDIT_TOOLS = frozenset(t for p in PROVIDERS.values() for t in p.edit_tools)


def get(src):
    return PROVIDERS.get(src, PROVIDERS['claude'])
