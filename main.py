"""mewmew_chatbot（喵喵）的仓库根启动入口，也是唯一受支持的启动方式。

第一次运行时，本入口会先确保身份/API Key/路径已经配置好，再启动 NcatBot；
旧机器会把同级 ``NcatBot/config.yaml`` 中的配置自动迁移过来。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _add_import_paths() -> None:
    """让仓库内的 bridge 模块和本地 NcatBot 源码都可被导入。"""
    for path in (ROOT / "bridge", ROOT):
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)

    explicit = os.environ.get("NBOT_NCATBOT_PATH")
    candidates = [Path(explicit).expanduser()] if explicit else []
    candidates.append(ROOT.parent / "NcatBot")
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if (resolved / "ncatbot").is_dir():
            text = str(resolved)
            if text not in sys.path:
                sys.path.insert(0, text)
            break


def _fix_stdio() -> None:
    """Windows 控制台不是 UTF-8 时，避免中文提示导致启动崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def _print_check(path: Path) -> None:
    from nbot.config import (
        get_api_key,
        get_bot_qq,
        get_data_dir,
        get_developer_name,
        get_developer_qq,
        get_ffmpeg_path,
        load_config,
    )

    config = load_config(path)
    print("mewmew_chatbot 配置检查")
    print(f"  配置文件      : {path}")
    print(f"  机器人 QQ     : {get_bot_qq(config) or '未设置'}")
    print(f"  开发者        : {get_developer_name(config)}({get_developer_qq(config) or '未设置'})")
    print(f"  插件目录      : {ROOT / 'plugins'}")
    print(f"  数据目录      : {get_data_dir(config)}")
    print(f"  FFmpeg        : {get_ffmpeg_path(config) or '自动查找'}")
    for name, label in (("deepseek", "DeepSeek"), ("ark", "火山方舟"), ("jkapi", "JKAPI")):
        print(f"  {label} Key   : {'已设置' if get_api_key(name, config) else '未设置'}")


def main(argv: list[str] | None = None) -> int:
    _fix_stdio()
    parser = argparse.ArgumentParser(description="启动 mewmew_chatbot（喵喵）")
    parser.add_argument("--config", help="指定 config.yaml 路径（默认使用仓库根目录）")
    parser.add_argument("--init-config", action="store_true", help="重新运行首次配置向导")
    parser.add_argument("--check-config", action="store_true", help="只检查配置，不启动机器人")
    args = parser.parse_args(argv)

    if args.config:
        config_file = Path(args.config).expanduser().resolve()
        os.environ["NBOT_CONFIG_PATH"] = str(config_file)
        os.environ["NCATBOT_CONFIG_PATH"] = str(config_file)
    elif not os.environ.get("NBOT_CONFIG_PATH") and not os.environ.get("NCATBOT_CONFIG_PATH"):
        # 默认锚定仓库根目录，保证从任意工作目录启动时都读写同一份配置。
        os.environ["NBOT_CONFIG_PATH"] = str(ROOT / "config.yaml")

    from nbot.config import (
        ConfigError,
        config_path,
        ensure_config,
        find_legacy_config,
        load_config,
        migrate_legacy_config,
        run_wizard,
    )

    try:
        if args.init_config:
            base = load_config()
            if not base:
                legacy = find_legacy_config()
                if legacy:
                    base = migrate_legacy_config(load_config(legacy))
            run_wizard(base)
            return 0

        config_file = ensure_config()
        if args.check_config:
            _print_check(config_file)
            return 0
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 1

    # 固定配置文件与工作目录，保证插件相对路径、NcatBot 配置读取一致。
    os.environ["NBOT_CONFIG_PATH"] = str(config_file)
    os.environ["NCATBOT_CONFIG_PATH"] = str(config_file)
    os.chdir(ROOT)
    _add_import_paths()

    try:
        import humanize_delay
        import infinite_reconnect
        from ncatbot.app import BotClient
    except Exception as exc:  # noqa: BLE001 - 启动阶段给出清晰诊断
        print(
            "无法导入 NcatBot。请先安装依赖（pip install -e .），"
            f"或把 NcatBot 源码放在 {ROOT.parent / 'NcatBot'}。原始错误: {exc}",
            file=sys.stderr,
        )
        return 1

    humanize_delay.install()
    infinite_reconnect.install()
    print(f"mewmew_chatbot 启动中，使用配置 {config_path()}，插件目录 {ROOT / 'plugins'}")
    bot = BotClient(plugins_dir=str(ROOT / "plugins"))
    bot.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
