"""插件入口导入冒烟测试：运行依赖缺失或入口损坏时会立即暴露。"""

from __future__ import annotations

import importlib

import pytest

PLUGIN_MODULES = (
    "plugins.darling_chat.main",
    "plugins.rvc_cover.main",
    "plugins.meme_maker.main",
)


@pytest.mark.parametrize("module_name", PLUGIN_MODULES)
def test_plugin_entry_imports(module_name: str) -> None:
    assert importlib.import_module(module_name)
