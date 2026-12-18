"""插件装配结构冒烟测试：防止拆分/组合时丢混入类、丢监听或重名覆盖。"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from plugins.darling_chat import main as plugin_main
from plugins.darling_chat.main import DarlingChatPlugin

ROOT = Path(__file__).resolve().parents[1]

MIXINS = (
    plugin_main.StateMixin,
    plugin_main.MessagingMixin,
    plugin_main.MemeMixin,
    plugin_main.BufferingMixin,
    plugin_main.UnlimitedMixin,
    plugin_main.SpeechMixin,
    plugin_main.ContextMixin,
    plugin_main.HandlersMixin,
)


def test_plugin_composes_every_mixin() -> None:
    assert issubclass(DarlingChatPlugin, plugin_main.NcatBotPlugin)
    mro = DarlingChatPlugin.__mro__
    for mixin in MIXINS:
        assert mixin in mro, f"{mixin.__name__} 未出现在插件 MRO 中"


@pytest.mark.parametrize(
    ("handler_name", "event_type"),
    [
        ("on_group_message", "message"),
        ("on_private_message", "message"),
        ("on_poke", "notice.notify"),
    ],
)
def test_handlers_are_registered(handler_name: str, event_type: str) -> None:
    handler = getattr(DarlingChatPlugin, handler_name)
    meta = getattr(handler, "__handler_meta__", None)
    assert meta is not None, f"{handler_name} 未经过 registrar 装饰器"
    assert meta["event_type"] == event_type


def test_no_duplicate_method_definitions() -> None:
    owners: dict[str, str] = {}
    for mixin in MIXINS:
        for name, value in vars(mixin).items():
            if callable(value) or isinstance(value, (staticmethod, classmethod)):
                assert name not in owners, f"{name} 同时定义在 {owners[name]} 和 {mixin.__name__}"
                owners[name] = mixin.__name__


def test_main_reexports_are_present() -> None:
    for name in plugin_main.__all__:
        assert hasattr(plugin_main, name), f"__all__ 中的 {name} 不存在"


def test_manifest_matches_plugin_class() -> None:
    manifest = tomllib.loads((ROOT / "plugins/darling_chat/manifest.toml").read_text(encoding="utf-8"))
    assert DarlingChatPlugin.name == manifest["name"]
    assert DarlingChatPlugin.version == manifest["version"]
