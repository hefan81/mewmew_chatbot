"""mewmew_chatbot 的统一配置入口。

这个模块负责四件事：

1. 读写仓库根目录的 ``config.yaml``（沿用 NcatBot 的配置格式）；
2. 在 ``nbot`` 段集中保存开发者身份、API Key、LLM 地址和可调路径；
3. 新设备首次启动时，用交互式向导询问这些信息并写回配置；
4. 旧设备升级时，从同级的 ``NcatBot/config.yaml`` 迁移插件里的重复配置。

所有插件都通过本模块读取配置，不应再各自保存一份 QQ 号、API Key 或
本机绝对路径。配置文件被 ``.gitignore`` 忽略，不要提交到仓库。
"""

from __future__ import annotations

import copy
import getpass
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

APP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_FILE = "config.yaml"
DEFAULT_ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_WS_URI = "ws://127.0.0.1:3001"

# NcatBot 自带的占位值，不能当作真实 QQ 号使用。
_PLACEHOLDER_QQ = {"", "123456"}
_API_KEY_ENV = {
    "deepseek": "NBOT_DEEPSEEK_API_KEY",
    "ark": "NBOT_ARK_API_KEY",
    "jkapi": "NBOT_JKAPI_API_KEY",
}
_NBOT_DEFAULTS: dict[str, Any] = {
    "developer": {"name": "开发者", "qq": ""},
    "llm": {"deepseek_base_url": "", "ark_base_url": DEFAULT_ARK_BASE_URL},
    "api_keys": {"deepseek": "", "ark": "", "jkapi": ""},
    "paths": {
        "data_dir": "data",
        "ffmpeg": "",
        "ffmpeg_search_dirs": [],
        "rvc_backend_dirs": [],
        "qq_files_dir": "",
        "meme_dir": "",
        "slang_reply_table": "",
        "snowluma_db": "",
    },
}


class ConfigError(RuntimeError):
    """配置缺失、格式错误或首次启动向导被取消。"""


def config_path() -> Path:
    """返回当前生效的配置文件路径。

    与 NcatBot 保持一致：优先读取环境变量，否则使用当前工作目录下的
    ``config.yaml``。仓库启动器会在加载 NcatBot 之前固定好工作目录。
    """
    raw = os.environ.get("NBOT_CONFIG_PATH") or os.environ.get("NCATBOT_CONFIG_PATH")
    if raw:
        return Path(os.path.expanduser(os.path.expandvars(raw))).resolve()
    return (Path.cwd() / DEFAULT_CONFIG_FILE).resolve()


def _merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        merged = copy.deepcopy(base)
        for key, value in override.items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = _merge(merged[key], value)
            else:
                merged[key] = copy.deepcopy(value)
        return merged
    return copy.deepcopy(override)


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读取配置；文件不存在或为空时返回 ``{}``。"""
    target = Path(path).expanduser().resolve() if path else config_path()
    if not target.exists():
        return {}
    try:
        with target.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取配置文件 {target}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件 {target} 的顶层必须是映射（YAML 对象）")
    return data


def save_config(config: Mapping[str, Any], path: str | Path | None = None) -> Path:
    """原子写入配置，并尽量保持中文可读。"""
    target = Path(path).expanduser().resolve() if path else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            yaml.safe_dump(
                dict(config),
                handle,
                allow_unicode=True,
                sort_keys=False,
                default_flow_style=False,
            )
        os.replace(temp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ConfigError(f"无法写入配置文件 {target}: {exc}") from exc
    return target


def get_nbot(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """返回补齐默认值后的 ``nbot`` 段。"""
    full = config if config is not None else load_config()
    section = full.get("nbot")
    if not isinstance(section, dict):
        section = {}
    return _merge(_NBOT_DEFAULTS, section)


def _get_nested(mapping: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
    current: Any = mapping
    for part in dotted.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return default
        current = current[part]
    return current


def resolve_path(value: str | os.PathLike[str], base: str | Path | None = None) -> Path:
    """展开 ``~``/环境变量；相对路径相对配置文件所在目录。"""
    text = os.path.expandvars(os.path.expanduser(str(value)))
    path = Path(text)
    if path.is_absolute():
        return path
    anchor = Path(base) if base is not None else config_path().parent
    return (anchor / path).resolve()


def is_configured(config: Mapping[str, Any] | None = None) -> bool:
    """判断是否已完成第一次身份配置。"""
    full = config if config is not None else load_config()
    bot_qq = str(full.get("bot_uin") or "").strip()
    developer_qq = get_developer_qq(full)
    return bot_qq not in _PLACEHOLDER_QQ and developer_qq not in _PLACEHOLDER_QQ


def missing_keys(config: Mapping[str, Any] | None = None) -> list[str]:
    """列出首次配置仍缺少的身份项，便于报错提示。"""
    full = config if config is not None else load_config()
    missing: list[str] = []
    if str(full.get("bot_uin") or "").strip() in _PLACEHOLDER_QQ:
        missing.append("bot_uin（机器人 QQ 号）")
    if get_developer_qq(full) in _PLACEHOLDER_QQ:
        missing.append("root（开发者 QQ 号）")
    return missing


def get_developer_qq(config: Mapping[str, Any] | None = None) -> str:
    full = config if config is not None else load_config()
    section = get_nbot(full)
    explicit = str(_get_nested(section, "developer.qq", "") or "").strip()
    if explicit:
        return explicit
    return str(full.get("root") or "").strip()


def get_developer_name(config: Mapping[str, Any] | None = None) -> str:
    full = config if config is not None else load_config()
    return str(_get_nested(get_nbot(full), "developer.name", "开发者") or "开发者")


def get_bot_qq(config: Mapping[str, Any] | None = None) -> str:
    full = config if config is not None else load_config()
    return str(full.get("bot_uin") or "").strip()


def owner_display(fallback_name: str = "开发者", config: Mapping[str, Any] | None = None) -> str:
    """返回 ``名字(QQ)`` 形式的所有者展示文本。"""
    name = get_developer_name(config) or fallback_name
    qq = get_developer_qq(config)
    return f"{name}({qq})" if qq else name


def get_api_key(name: str, config: Mapping[str, Any] | None = None) -> str:
    """读取 API Key；环境变量优先，便于不把密钥写进文件。"""
    full = config if config is not None else load_config()
    env_name = _API_KEY_ENV.get(name)
    if env_name:
        env_value = os.environ.get(env_name, "").strip()
        if env_value:
            return env_value
    value = _get_nested(get_nbot(full), f"api_keys.{name}", "")
    return str(value or "").strip()


def get_llm_setting(name: str, config: Mapping[str, Any] | None = None) -> str:
    full = config if config is not None else load_config()
    value = _get_nested(get_nbot(full), f"llm.{name}", "")
    if name == "ark_base_url" and not value:
        return DEFAULT_ARK_BASE_URL
    return str(value or "").strip()


def get_path_setting(name: str, config: Mapping[str, Any] | None = None) -> str:
    full = config if config is not None else load_config()
    value = _get_nested(get_nbot(full), f"paths.{name}", "")
    return str(value or "").strip()


def get_path(name: str, config: Mapping[str, Any] | None = None) -> Path:
    """读取单个路径并解析为绝对路径。"""
    value = get_path_setting(name, config)
    if not value:
        if name == "data_dir":
            return resolve_path(_NBOT_DEFAULTS["paths"]["data_dir"], base=config_path().parent)
        return Path()
    return resolve_path(value)


def get_path_list(name: str, config: Mapping[str, Any] | None = None) -> list[Path]:
    """读取路径列表（YAML 列表或分号/换行分隔的字符串）。"""
    full = config if config is not None else load_config()
    raw = _get_nested(get_nbot(full), f"paths.{name}", [])
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[;\n]", raw) if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(part).strip() for part in raw if str(part).strip()]
    else:
        items = [str(raw).strip()] if str(raw).strip() else []
    return [resolve_path(item) for item in items]


def get_data_dir(config: Mapping[str, Any] | None = None) -> Path:
    return get_path("data_dir", config)


def get_plugin_data_dir(
    plugin_name: str,
    config: Mapping[str, Any] | None = None,
) -> Path:
    """插件运行数据目录：共享 data 根目录下按插件名分文件夹。"""
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(plugin_name)).strip("._") or "plugin"
    return get_data_dir(config) / safe_name


def get_qq_files_dir(config: Mapping[str, Any] | None = None) -> Path:
    """QQ 本地文件根目录；未配置时回退到系统默认位置。"""
    raw = get_path_setting("qq_files_dir", config)
    if raw:
        return resolve_path(raw)
    return Path.home() / "Documents" / "Tencent Files"


def get_ffmpeg_path(config: Mapping[str, Any] | None = None) -> str:
    raw = get_path_setting("ffmpeg", config)
    return str(resolve_path(raw)) if raw else ""


def get_slang_table_path(config: Mapping[str, Any] | None = None) -> Path | None:
    raw = get_path_setting("slang_reply_table", config)
    return resolve_path(raw) if raw else None


def get_meme_dir(config: Mapping[str, Any] | None = None) -> Path:
    raw = get_path_setting("meme_dir", config)
    if raw:
        return resolve_path(raw)
    return get_plugin_data_dir("meme_maker", config)


def get_adapter(config: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    full = config if config is not None else load_config()
    adapters = full.get("adapters")
    if isinstance(adapters, list):
        for item in adapters:
            if isinstance(item, dict):
                return item
    return None


def _set_nested(mapping: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    current = mapping
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = value


def _move_setting(
    source: dict[str, Any],
    source_key: str,
    target: dict[str, Any],
    dotted: str,
) -> None:
    if source_key not in source:
        return
    value = source.pop(source_key)
    if value in (None, ""):
        return
    if _get_nested(target, dotted) in (None, "", []):
        _set_nested(target, dotted, copy.deepcopy(value))


def find_legacy_config() -> Path | None:
    """寻找旧运行目录里的配置，用于首次启动自动迁移。"""
    explicit = os.environ.get("NBOT_LEGACY_CONFIG")
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.extend(
        [
            APP_ROOT.parent / "NcatBot" / "config.yaml",
            APP_ROOT / "legacy-config.yaml",
        ]
    )
    current = config_path()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved != current and resolved.is_file():
            return resolved
    return None


def migrate_legacy_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """把旧版插件配置迁移到 ``nbot`` 段，同时保留所有调参项。

    只做“提升/复制”而不删除插件自己的行为参数（如历史长度、模型名、
    群白名单等），因此旧插件仍能正常工作；重复的密钥、地址、身份和路径
    会优先使用已有的 ``nbot`` 段，缺少时才从旧字段补齐。
    """
    result = copy.deepcopy(dict(config))
    raw_nbot = result.get("nbot")
    if not isinstance(raw_nbot, dict):
        raw_nbot = {}
    migrated_nbot = copy.deepcopy(raw_nbot)

    plugin = result.get("plugin")
    plugin_configs = plugin.get("plugin_configs") if isinstance(plugin, dict) else None
    if not isinstance(plugin_configs, dict):
        plugin_configs = {}

    darling = plugin_configs.get("darling_chat")
    darling_chat = darling if isinstance(darling, dict) else {}
    _move_setting(darling_chat, "owner_name", migrated_nbot, "developer.name")
    _move_setting(darling_chat, "deepseek_base_url", migrated_nbot, "llm.deepseek_base_url")
    _move_setting(darling_chat, "ark_base_url", migrated_nbot, "llm.ark_base_url")
    _move_setting(darling_chat, "deepseek_api_key", migrated_nbot, "api_keys.deepseek")
    _move_setting(darling_chat, "ark_api_key", migrated_nbot, "api_keys.ark")

    good_id = str(darling_chat.pop("good_id", "") or "").strip()
    root = str(result.get("root") or "").strip()
    if good_id:
        if root in _PLACEHOLDER_QQ:
            result["root"] = good_id
        else:
            explicit = str(_get_nested(migrated_nbot, "developer.qq", "") or "").strip()
            if not explicit:
                _set_nested(migrated_nbot, "developer.qq", good_id)

    rvc = plugin_configs.get("rvc_cover")
    rvc_cover = rvc if isinstance(rvc, dict) else {}
    _move_setting(rvc_cover, "jkapi_api_key", migrated_nbot, "api_keys.jkapi")
    _move_setting(rvc_cover, "ffmpeg_path", migrated_nbot, "paths.ffmpeg")

    meme = plugin_configs.get("meme_maker")
    meme_maker = meme if isinstance(meme, dict) else {}
    _move_setting(meme_maker, "meme_dir", migrated_nbot, "paths.meme_dir")

    _move_setting(darling_chat, "slang_reply_table_path", migrated_nbot, "paths.slang_reply_table")

    _set_nested(migrated_nbot, "paths.data_dir", _get_nested(migrated_nbot, "paths.data_dir", "data") or "data")
    result["nbot"] = _merge(_NBOT_DEFAULTS, migrated_nbot)

    # 旧配置里不存在 adapters 时，给一个可用的本地 WebSocket 默认项。
    if not result.get("adapters"):
        result["adapters"] = [
            {
                "type": "snowluma",
                "platform": "qq",
                "enabled": True,
                "config": {
                    "ws_uri": DEFAULT_WS_URI,
                    "ws_token": "",
                    "skip_setup": True,
                },
            }
        ]

    return result


def _prompt(ask: Callable[[str], str], question: str, default: str = "") -> str:
    suffix = f" [{default}]" if default not in (None, "") else ""
    try:
        raw = ask(f"{question}{suffix}: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise ConfigError("首次配置向导已取消，未写入配置。") from exc
    text = "" if raw is None else str(raw).strip()
    return text or str(default or "")


def _prompt_secret(
    ask_secret: Callable[[str], str],
    question: str,
    existing: str = "",
) -> str:
    hint = "（留空保持当前值）" if existing else "（可先留空，稍后在 config.yaml 填写）"
    try:
        raw = ask_secret(f"{question}{hint}: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise ConfigError("首次配置向导已取消，未写入配置。") from exc
    text = "" if raw is None else str(raw).strip()
    return text or existing


def _ask_qq(ask: Callable[[str], str], question: str, default: str, out: Callable[[str], None]) -> str:
    while True:
        value = _prompt(ask, question, default)
        if value and value.isdigit():
            return value
        out("QQ 号必须是纯数字，请重新输入。")


def _split_dirs(raw: str) -> list[str]:
    return [part.strip() for part in re.split(r"[;\n]", raw) if part.strip()]


def run_wizard(
    config: Mapping[str, Any] | None = None,
    path: str | Path | None = None,
    *,
    ask: Callable[[str], str] | None = None,
    ask_secret: Callable[[str], str] | None = None,
    out: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """交互式填写/修改身份、API Key 和路径，并立即写盘。

    ``ask``/``ask_secret`` 可注入，供测试使用；默认分别使用 ``input`` 和
    ``getpass``。返回写盘后的完整配置。
    """
    target = Path(path).expanduser().resolve() if path else config_path()
    base = copy.deepcopy(dict(config)) if config is not None else load_config(target)
    if not base:
        legacy = find_legacy_config()
        if legacy:
            base = migrate_legacy_config(load_config(legacy))
    ask = ask or input
    out = out or print
    if ask_secret is None:

        def ask_secret(prompt: str) -> str:
            if sys.stdin is not None and sys.stdin.isatty():
                return getpass.getpass(prompt)
            return input(prompt)

    nbot = get_nbot(base)
    base["nbot"] = nbot
    adapter = get_adapter(base)
    if adapter is None:
        adapter = {
            "type": "snowluma",
            "platform": "qq",
            "enabled": True,
            "config": {},
        }
        adapters = base.get("adapters")
        if not isinstance(adapters, list):
            adapters = []
            base["adapters"] = adapters
        adapters.append(adapter)
    adapter_config = adapter.get("config")
    if not isinstance(adapter_config, dict):
        adapter_config = {}
        adapter["config"] = adapter_config

    bot_default = str(base.get("bot_uin") or "").strip()
    if bot_default in _PLACEHOLDER_QQ:
        bot_default = ""
    bot_qq = _ask_qq(ask, "机器人 QQ 号（bot_uin）", bot_default, out)

    dev_default = get_developer_qq(base)
    if dev_default in _PLACEHOLDER_QQ:
        dev_default = ""
    dev_qq = _ask_qq(ask, "开发者 QQ 号（root / 所有者）", dev_default, out)

    dev_name = _prompt(ask, "开发者昵称（用于提示词和身份展示）", get_developer_name(base))
    ws_uri = _prompt(ask, "协议端 WebSocket 地址", str(adapter_config.get("ws_uri") or DEFAULT_WS_URI))
    ws_token = _prompt_secret(
        ask_secret,
        "协议端 WebSocket Token（脱敏显示，可留空）",
        str(adapter_config.get("ws_token") or ""),
    )

    deepseek_base = _prompt(
        ask,
        "DeepSeek/OpenAI 兼容 API 基础地址",
        str(_get_nested(nbot, "llm.deepseek_base_url", "") or ""),
    )
    deepseek_key = _prompt_secret(ask_secret, "DeepSeek API Key", get_api_key("deepseek", base))
    ark_base = _prompt(
        ask,
        "火山方舟 API 基础地址",
        str(_get_nested(nbot, "llm.ark_base_url", "") or DEFAULT_ARK_BASE_URL),
    )
    ark_key = _prompt_secret(ask_secret, "火山方舟 API Key", get_api_key("ark", base))
    jkapi_key = _prompt_secret(ask_secret, "JKAPI Key（RVC 插件用）", get_api_key("jkapi", base))

    data_dir = _prompt(ask, "共享数据目录", str(_get_nested(nbot, "paths.data_dir", "data") or "data"))
    ffmpeg_path = _prompt(
        ask,
        "FFmpeg 可执行文件路径（可留空自动查找）",
        str(_get_nested(nbot, "paths.ffmpeg", "") or ""),
    )
    ffmpeg_dirs_raw = _prompt(
        ask,
        "额外 FFmpeg 搜索目录（多个用 ; 分隔，可留空）",
        "; ".join(str(item) for item in get_path_list("ffmpeg_search_dirs", base)),
    )
    rvc_dirs_raw = _prompt(
        ask,
        "RVC 后端搜索目录（多个用 ; 分隔，可留空）",
        "; ".join(str(item) for item in get_path_list("rvc_backend_dirs", base)),
    )
    qq_files_dir = _prompt(
        ask,
        "QQ 本地文件根目录（留空使用系统默认 Documents/Tencent Files）",
        str(_get_nested(nbot, "paths.qq_files_dir", "") or ""),
    )
    meme_dir = _prompt(
        ask,
        "自定义表情包目录（留空使用插件自带表情包）",
        str(_get_nested(nbot, "paths.meme_dir", "") or ""),
    )
    slang_table = _prompt(
        ask,
        "自定义 slang 回复表路径（留空使用插件内置表）",
        str(_get_nested(nbot, "paths.slang_reply_table", "") or ""),
    )
    snowluma_db = _prompt(
        ask,
        "SnowLuma 消息数据库路径（用于每日统计，可留空）",
        str(_get_nested(nbot, "paths.snowluma_db", "") or ""),
    )

    base["bot_uin"] = bot_qq
    base["root"] = dev_qq
    _set_nested(nbot, "developer.name", dev_name or "开发者")
    # 向导统一以 root 作为开发者 QQ，不再保留重复的 developer.qq 覆盖项。
    developer = nbot.get("developer")
    if isinstance(developer, dict):
        developer.pop("qq", None)
    _set_nested(nbot, "llm.deepseek_base_url", deepseek_base)
    _set_nested(nbot, "llm.ark_base_url", ark_base or DEFAULT_ARK_BASE_URL)
    _set_nested(nbot, "api_keys.deepseek", deepseek_key)
    _set_nested(nbot, "api_keys.ark", ark_key)
    _set_nested(nbot, "api_keys.jkapi", jkapi_key)
    _set_nested(nbot, "paths.data_dir", data_dir or "data")
    _set_nested(nbot, "paths.ffmpeg", ffmpeg_path)
    _set_nested(nbot, "paths.ffmpeg_search_dirs", _split_dirs(ffmpeg_dirs_raw))
    _set_nested(nbot, "paths.rvc_backend_dirs", _split_dirs(rvc_dirs_raw))
    _set_nested(nbot, "paths.qq_files_dir", qq_files_dir)
    _set_nested(nbot, "paths.meme_dir", meme_dir)
    _set_nested(nbot, "paths.slang_reply_table", slang_table)
    _set_nested(nbot, "paths.snowluma_db", snowluma_db)
    adapter_config["ws_uri"] = ws_uri
    adapter_config["ws_token"] = ws_token

    save_config(base, target)
    out(f"配置已保存到 {target}（该文件已被 .gitignore 忽略，请不要提交）")
    out("提示：敏感信息也可以改为环境变量 NBOT_DEEPSEEK_API_KEY / NBOT_ARK_API_KEY / NBOT_JKAPI_API_KEY 提供。")
    return base


def ensure_config(
    path: str | Path | None = None,
    *,
    interactive: bool | None = None,
    ask: Callable[[str], str] | None = None,
    ask_secret: Callable[[str], str] | None = None,
) -> Path:
    """确保配置中有真实身份；必要时自动迁移旧配置或启动首次向导。"""
    target = Path(path).expanduser().resolve() if path else config_path()
    existing = load_config(target)
    if is_configured(existing):
        return target

    base = existing
    if not existing:
        legacy = find_legacy_config()
        if legacy:
            migrated = migrate_legacy_config(load_config(legacy))
            if migrated:
                save_config(migrated, target)
                base = migrated
                if is_configured(migrated):
                    return target

    if interactive is None:
        interactive = bool(
            sys.stdin is not None and sys.stdout is not None and sys.stdin.isatty() and sys.stdout.isatty()
        )
    if not interactive:
        missing = "、".join(missing_keys(base)) or "身份配置"
        raise ConfigError(
            f"配置文件 {target} 尚未完成首次配置（缺少 {missing}）。"
            "请运行 `python main.py --init-config`，或在终端中直接运行 `python main.py`。"
        )
    run_wizard(base, target, ask=ask, ask_secret=ask_secret)
    return target


def apply_plugin_config(plugin: Any, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """把中央配置注入 NcatBot 插件实例的 ``self.config``（仅内存）。

    保留插件自己的调参项和白名单；只覆盖中央管理的身份/密钥/地址/路径。
    使用 ``self.config.update`` 而不是 ``set_config``，避免反向写回 YAML。
    """
    full = config if config is not None else load_config()
    developer_qq = get_developer_qq(full)
    plugin_config = getattr(plugin, "config", None)
    if not isinstance(plugin_config, dict):
        plugin_config = {}
        try:
            plugin.config = plugin_config
        except Exception:
            pass

    updates: dict[str, Any] = {
        "owner_name": get_developer_name(full),
        "good_id": developer_qq,
        "deepseek_base_url": get_llm_setting("deepseek_base_url", full),
        "ark_base_url": get_llm_setting("ark_base_url", full),
        "deepseek_api_key": get_api_key("deepseek", full),
        "ark_api_key": get_api_key("ark", full),
        "jkapi_api_key": get_api_key("jkapi", full),
        "ffmpeg_path": get_ffmpeg_path(full),
        "data_dir": str(
            get_plugin_data_dir(str(getattr(plugin, "name", "") or ""), full)
            if getattr(plugin, "name", "")
            else get_data_dir(full)
        ),
        "qq_files_dir": str(get_qq_files_dir(full)),
        "slang_reply_table_path": str(get_slang_table_path(full) or ""),
        "bot_qq": get_bot_qq(full),
        "ffmpeg_search_dirs": [str(item) for item in get_path_list("ffmpeg_search_dirs", full)],
        "rvc_backend_dirs": [str(item) for item in get_path_list("rvc_backend_dirs", full)],
    }
    for key, value in updates.items():
        if value not in (None, ""):
            plugin_config[key] = value
        elif key not in plugin_config:
            plugin_config[key] = value
    return plugin_config
