"""记录本进程「发出去」的消息 id → 内容。

为什么需要它：OpenQQ 的引用段里给的 id 与消息事件的 message_id 不是同一套编号
（引用 id = 解析引用时给被引用消息新分配的自增 id，见 <repo>\\OpenQQ\\src\\
main.mjs 里的 Wr() 分配器）。被引用的如果是**机器人自己发出的消息**，本地只缓存
收到的消息是查不到的，所以这里把出站消息也记一份。

用法：humanize_delay.install() 会在 OB11Protocol.call 里调用 record()；
darling_chat 解析引用时用 get(message_id) 取回。
"""

import time
from collections import OrderedDict
from typing import Optional

_MAX = 800
_TTL = 3600.0

sent: "OrderedDict[str, dict]" = OrderedDict()


def _message_of(params: dict) -> list:
    """把出站参数里的 message 统一成消息段列表"""
    msg = (params or {}).get("message")
    if isinstance(msg, list):
        return msg
    if isinstance(msg, dict):
        return [msg]
    if isinstance(msg, str) and msg:
        return [{"type": "text", "data": {"text": msg}}]
    return []


def record(action: str, params: Optional[dict], response) -> None:
    """记录一次成功发送（action 形如 send_group_msg，response 为协议端原始返回）"""
    try:
        if not action or not action.startswith(("send_", "post_")):
            return
        data = response.get("data") if isinstance(response, dict) else None
        mid = None
        if isinstance(data, dict):
            mid = data.get("message_id")
        if mid is None and isinstance(response, dict):
            mid = response.get("message_id")
        if mid is None:
            return
        params = params or {}
        sent[str(mid)] = {
            "message": _message_of(params),
            "time": time.time(),
            "action": action,
            "target": params.get("group_id") or params.get("user_id") or "",
        }
        sent.move_to_end(str(mid))
        while len(sent) > _MAX:
            sent.popitem(last=False)
    except Exception:
        pass


def get(message_id) -> Optional[dict]:
    """按 message_id 取回自己发过的消息（过期返回 None）"""
    try:
        item = sent.get(str(message_id))
        if not item:
            return None
        if time.time() - float(item.get("time") or 0) > _TTL:
            sent.pop(str(message_id), None)
            return None
        return item
    except Exception:
        return None


def size() -> int:
    return len(sent)
