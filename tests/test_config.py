"""统一配置、首次启动向导和旧配置迁移的单元测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from nbot import config as cfg


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("NBOT_CONFIG_PATH", "NCATBOT_CONFIG_PATH", "NBOT_LEGACY_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    for name in ("NBOT_DEEPSEEK_API_KEY", "NBOT_ARK_API_KEY", "NBOT_JKAPI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NBOT_CONFIG_PATH", str(tmp_path / "config.yaml"))


def test_config_path_uses_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "custom.yaml"
    monkeypatch.delenv("NBOT_CONFIG_PATH", raising=False)
    monkeypatch.setenv("NCATBOT_CONFIG_PATH", str(target))
    assert cfg.config_path() == target.resolve()


def test_load_config_defaults_and_identity() -> None:
    assert cfg.get_nbot({"nbot": {}})["paths"]["data_dir"] == "data"
    assert not cfg.is_configured({})
    assert cfg.missing_keys({})
    assert cfg.is_configured({"bot_uin": "10001", "root": "20002"})
    assert cfg.get_developer_qq({"bot_uin": "10001", "root": "20002"}) == "20002"
    assert cfg.get_developer_qq({"nbot": {"developer": {"qq": "30003"}}, "root": "20002"}) == "30003"
    assert cfg.owner_display(config={"nbot": {"developer": {"name": "猫", "qq": "30003"}}}) == "猫(30003)"


def test_api_key_env_overrides_config(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {"nbot": {"api_keys": {"deepseek": "file-key", "ark": "file-ark"}}}
    monkeypatch.setenv("NBOT_DEEPSEEK_API_KEY", "env-key")
    assert cfg.get_api_key("deepseek", data) == "env-key"
    assert cfg.get_api_key("ark", data) == "file-ark"


def test_paths_resolve_relative_to_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    monkeypatch.setenv("NBOT_CONFIG_PATH", str(target))
    external_ffmpeg = tmp_path / "external" / "ffmpeg-bin"
    external_rvc = tmp_path / "external" / "rvc"
    data = {
        "nbot": {
            "paths": {
                "data_dir": "runtime/data",
                "ffmpeg_search_dirs": f"tools; {external_ffmpeg}",
                "rvc_backend_dirs": ["backends", str(external_rvc)],
            }
        }
    }
    assert cfg.get_data_dir(data) == (tmp_path / "runtime" / "data").resolve()
    assert cfg.get_plugin_data_dir("rvc_cover", data) == (tmp_path / "runtime" / "data" / "rvc_cover").resolve()
    assert cfg.get_path_list("ffmpeg_search_dirs", data) == [
        (tmp_path / "tools").resolve(),
        external_ffmpeg.resolve(),
    ]
    assert cfg.get_path_list("rvc_backend_dirs", data) == [
        (tmp_path / "backends").resolve(),
        external_rvc.resolve(),
    ]
    assert cfg.get_meme_dir(data) == (tmp_path / "runtime" / "data" / "meme_maker").resolve()


def test_migrate_legacy_config_moves_shared_values() -> None:
    legacy = {
        "bot_uin": "10001",
        "root": "123456",
        "plugin": {
            "plugin_configs": {
                "darling_chat": {
                    "owner_name": "旧昵称",
                    "good_id": "20002",
                    "deepseek_base_url": "https://example.test/v1",
                    "deepseek_api_key": "sk-old",
                    "ark_base_url": "",
                    "ark_api_key": "ark-old",
                    "history_limit": 30,
                    "deep_thinking": True,
                },
                "rvc_cover": {
                    "jkapi_api_key": "jk-old",
                    "ffmpeg_path": "D:/tools/ffmpeg.exe",
                    "rvc_base_url": "http://127.0.0.1:7860",
                },
                "meme_maker": {"meme_dir": "D:/memes"},
            }
        },
    }
    result = cfg.migrate_legacy_config(legacy)
    nbot = result["nbot"]
    assert result["root"] == "20002"
    assert nbot["developer"]["name"] == "旧昵称"
    assert not nbot["developer"].get("qq")
    assert cfg.get_developer_qq(result) == "20002"
    assert nbot["llm"]["deepseek_base_url"] == "https://example.test/v1"
    assert nbot["api_keys"] == {"deepseek": "sk-old", "ark": "ark-old", "jkapi": "jk-old"}
    assert nbot["paths"]["ffmpeg"] == "D:/tools/ffmpeg.exe"
    assert nbot["paths"]["meme_dir"] == "D:/memes"
    assert result["adapters"][0]["config"]["ws_uri"] == "ws://127.0.0.1:3001"
    plugin = result["plugin"]["plugin_configs"]
    assert plugin["darling_chat"]["history_limit"] == 30
    assert plugin["darling_chat"]["deep_thinking"] is True
    assert plugin["rvc_cover"]["rvc_base_url"] == "http://127.0.0.1:7860"


def test_migrate_keeps_existing_nbot_values() -> None:
    legacy = {
        "nbot": {"developer": {"name": "新昵称", "qq": "30003"}, "api_keys": {"deepseek": "keep"}},
        "plugin": {"plugin_configs": {"darling_chat": {"owner_name": "旧", "deepseek_api_key": "old"}}},
    }
    nbot = cfg.migrate_legacy_config(legacy)["nbot"]
    assert nbot["developer"]["name"] == "新昵称"
    assert nbot["developer"]["qq"] == "30003"
    assert nbot["api_keys"]["deepseek"] == "keep"


def test_wizard_writes_central_config(tmp_path: Path) -> None:
    target = tmp_path / "new-config.yaml"
    answers = iter(
        [
            "10001",  # bot QQ
            "30003",  # developer QQ
            "猫猫",  # developer name
            "ws://127.0.0.1:3001",  # adapter ws uri
            "ws-token",  # adapter ws token
            "https://example.test/v1",  # deepseek base
            "sk-new",  # deepseek key
            "",  # ark base -> default
            "ark-new",  # ark key
            "jk-new",  # jkapi key
            "runtime",  # data dir
            "D:/ffmpeg/ffmpeg.exe",  # ffmpeg path
            "D:/ffmpeg; D:/tools",  # ffmpeg search dirs
            "E:/RVC",  # rvc backend dirs
            "D:/QQ Files",  # qq files dir
            "D:/memes",  # meme dir
            "D:/slang.json",  # slang table
            "",  # snowluma db (optional)
        ]
    )
    out: list[str] = []
    result = cfg.run_wizard(
        path=target,
        ask=lambda _prompt: next(answers),
        ask_secret=lambda _prompt: next(answers),
        out=out.append,
    )
    assert target.is_file()
    assert result["bot_uin"] == "10001"
    assert result["root"] == "30003"
    assert "qq" not in result["nbot"]["developer"]
    assert result["nbot"]["developer"]["name"] == "猫猫"
    assert result["nbot"]["llm"]["deepseek_base_url"] == "https://example.test/v1"
    assert result["nbot"]["llm"]["ark_base_url"] == cfg.DEFAULT_ARK_BASE_URL
    assert result["nbot"]["api_keys"]["ark"] == "ark-new"
    assert result["nbot"]["paths"]["ffmpeg_search_dirs"] == ["D:/ffmpeg", "D:/tools"]
    assert result["nbot"]["paths"]["snowluma_db"] == ""
    assert result["adapters"][0]["config"]["ws_token"] == "ws-token"
    saved = cfg.load_config(target)
    assert saved["nbot"]["api_keys"]["deepseek"] == "sk-new"
    assert any("配置已保存" in line for line in out)


def test_ensure_config_noninteractive_requires_init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg, "find_legacy_config", lambda: None)
    target = tmp_path / "missing.yaml"
    with pytest.raises(cfg.ConfigError, match="首次配置"):
        cfg.ensure_config(target, interactive=False)


def test_apply_plugin_config_overrides_identity_and_paths(tmp_path: Path) -> None:
    data = {
        "bot_uin": "10001",
        "root": "20002",
        "nbot": {
            "developer": {"name": "猫", "qq": "20002"},
            "api_keys": {"deepseek": "sk-new", "ark": "ark-new", "jkapi": "jk-new"},
            "llm": {"deepseek_base_url": "https://example.test/v1"},
            "paths": {"data_dir": str(tmp_path / "data")},
        },
    }
    plugin = SimpleNamespace(name="darling_chat", config={"deepseek_api_key": "old", "history_limit": 30})
    merged = cfg.apply_plugin_config(plugin, data)
    assert merged["owner_name"] == "猫"
    assert merged["good_id"] == "20002"
    assert merged["deepseek_api_key"] == "sk-new"
    assert merged["ark_base_url"] == cfg.DEFAULT_ARK_BASE_URL
    assert merged["data_dir"] == str(tmp_path / "data" / "darling_chat")
    assert merged["history_limit"] == 30
    assert plugin.config is merged


def test_save_config_is_valid_yaml(tmp_path: Path) -> None:
    target = tmp_path / "dir" / "config.yaml"
    cfg.save_config({"bot_uin": "10001", "nbot": {"developer": {"name": "猫"}}}, target)
    saved = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert saved["bot_uin"] == "10001"
    assert saved["nbot"]["developer"]["name"] == "猫"
