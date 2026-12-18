"""让 NcatBot 的 WebSocket 重连变成"几乎无限次"。

背景：``ncatbot/adapter/napcat/connection/websocket.py`` 里
``_MAX_RECONNECT_ATTEMPTS = 5``，一轮 5 次（1/2/4/8s 退避）失败后
``_reconnect()`` 返回 False，``listen()`` 抛 ConnectionError，整个 bot 就退出。
协议端（SnowLuma / OpenQQ）重启、QQ 掉线、机器休眠醒来时都会踩到。

做法：进程内把该模块的全局 ``_MAX_RECONNECT_ATTEMPTS`` 调大。
``_reconnect()`` 每次调用都会重新读这个全局，所以改一次就生效，
退避上限仍是 ``_RECONNECT_MAX_DELAY``（30s），不会疯狂刷连接。
不修改 site-packages，升级 ncatbot 不会冲突。

可用环境变量 ``NBOT_MAX_RECONNECT`` 覆盖（默认 100000）。
"""

import os

from ncatbot.adapter.napcat.connection import websocket as _ws

DEFAULT_ATTEMPTS = 100000


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


ATTEMPTS = max(5, _env_int("NBOT_MAX_RECONNECT", DEFAULT_ATTEMPTS))
_installed = False


def install() -> None:
    """把重连次数改成近乎无限（幂等）。"""
    global _installed
    if _installed:
        return
    old = getattr(_ws, "_MAX_RECONNECT_ATTEMPTS", None)
    _ws._MAX_RECONNECT_ATTEMPTS = ATTEMPTS
    _installed = True
    print(
        f"[infinite_reconnect] reconnect attempts: {old} -> {_ws._MAX_RECONNECT_ATTEMPTS} "
        f"(backoff cap {getattr(_ws, '_RECONNECT_MAX_DELAY', '?')}s)"
    )
