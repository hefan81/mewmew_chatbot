"""给所有出站消息加"人类化"随机延迟。

设计要点（需求见聊天记录 m00474 / 用户选择 m00484）：
- 唯一收口：在 ``OB11Protocol.call`` 处拦截。插件里的 send_group_msg /
  send_private_msg、event.reply()、图片/表情包/转发，全部经过这一个方法，
  所以一处拦截即可覆盖所有出站消息。
- 每轮只延迟一次：同一 (动作, 目标) 的连发（比如被拆成多段的回复）只在
  第一条之前等待，后续消息落在 BURST_WINDOW 秒内就直接发出，保持节奏自然。
- 查询类动作（get_login_info / get_group_list 等）完全不受影响。
- 不修改 site-packages：只在进程内 monkeypatch，升级 ncatbot 不会冲突。

可用环境变量调整（默认即需求里的 1–3 秒）：
  NBOT_DELAY_MIN     最小延迟秒数，默认 1.0；设为 0 且 MAX 也设为 0 则整体关闭
  NBOT_DELAY_MAX     最大延迟秒数，默认 3.0
  NBOT_DELAY_BURST   连发合并窗口秒数，默认 6.0
"""

import asyncio
import os
import random
import time
from typing import Optional

from ncatbot.adapter.napcat.connection.protocol import OB11Protocol

import msg_registry

# 会真的把消息发出去的动作（其余动作一律不加延迟）
SEND_ACTIONS = frozenset(
    {
        "send_group_msg",
        "send_private_msg",
        "send_msg",
        "send_forward_msg",
        "send_group_forward_msg",
        "send_group_file",
        "send_private_file",
    }
)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


DELAY_MIN = _env_float("NBOT_DELAY_MIN", 1.0)
DELAY_MAX = _env_float("NBOT_DELAY_MAX", 3.0)
BURST_WINDOW = _env_float("NBOT_DELAY_BURST", 6.0)

# (action, 目标) -> 上一次发出消息的 monotonic 时间
_last_send: "dict[tuple, float]" = {}
_stats = {"delayed": 0, "passed": 0}
_installed = False


def _target_key(action: str, params: Optional[dict]) -> tuple:
    params = params or {}
    target = params.get("group_id") or params.get("user_id") or ""
    return (action, str(target))


def _delay_seconds() -> float:
    lo = max(0.0, DELAY_MIN)
    hi = max(lo, DELAY_MAX)
    return random.uniform(lo, hi)


async def _maybe_delay(action: str, params: Optional[dict]) -> float:
    """真正发送前的延迟。返回本次等待的秒数（0 表示当作连发放行）。"""
    if action not in SEND_ACTIONS or DELAY_MAX <= 0:
        return 0.0

    key = _target_key(action, params)
    now = time.monotonic()
    last = _last_send.get(key)
    if last is not None and (now - last) <= BURST_WINDOW:
        # 同一轮的后续分段：直接发，只刷新计时
        _last_send[key] = now
        _stats["passed"] += 1
        return 0.0

    delay = _delay_seconds()
    if delay > 0:
        await asyncio.sleep(delay)
    _last_send[key] = time.monotonic()
    _stats["delayed"] += 1
    if len(_last_send) > 512:
        cutoff = time.monotonic() - BURST_WINDOW
        for k in [k for k, ts in _last_send.items() if ts < cutoff]:
            _last_send.pop(k, None)
    return delay


def install() -> None:
    """把延迟逻辑挂到 OB11Protocol.call 上（幂等）。"""
    global _installed
    if _installed:
        return

    original = OB11Protocol.call

    async def call(self, action, params=None, timeout=30.0):
        await _maybe_delay(action, params)
        resp = await original(self, action, params, timeout)
        # 顺手记下自己发出去的消息 id，供引用还原使用
        msg_registry.record(action, params, resp)
        return resp

    call.__name__ = getattr(original, "__name__", "call")
    call.__doc__ = getattr(original, "__doc__", None)
    OB11Protocol.call = call
    _installed = True


def stats() -> dict:
    return dict(_stats)
