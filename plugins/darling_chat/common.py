"""darling_chat 公共常量与小工具：戳一戳/兄弟插件指令/QQ 本地图片/线程化调用。"""

import asyncio
import os
import random
import re
import time

import requests
from ncatbot.utils import get_log

from nbot.config import get_qq_files_dir, owner_display

LOG = get_log("DarlingChat")


# ---- 戳一戳（拍一拍）的预留回话池 ----
# 好友/群友戳 bot 时随机抽一句回过去；config 里的 poke_replies 可以整体覆盖。
DEFAULT_POKE_REPLIES = (
    "主人又戳喵喵！小手不疼吗喵？",
    "哼，主人戳得喵喵脸都痒啦喵！",
    "主人不许戳啦，喵喵要躲好喵~",
    "主人戳一下，喵喵就粘上来喵~",
    "主人再戳，喵喵就蹭主人手啦喵~",
    "嘿嘿，主人多戳几下也没关系喵~",
    "哼，主人故意逗喵喵是不是喵？",
    "主人抱抱喵喵就不跟你计较喵~",
    "喵！主人再戳，喵喵就咬袖口啦喵！",
    "喵喵尾巴都被主人戳晃啦喵~",
    "主人戳喵喵干嘛呀喵~",
    "哎呀主人吓喵喵一跳喵！",
    "被主人戳得喵喵脸都红了喵~",
    "不准主人再乱戳喵喵了喵！",
    "喵喵正在犯困，主人别闹喵~",
    "主人戳这么用力，很疼的喵！",
    "主人是想跟喵喵玩对不对喵？",
    "主人再戳，喵喵就要撒娇了喵~",
    "干嘛突然戳喵喵呀，主人坏喵！",
    "主人是不是手痒想揉喵喵啦喵？",
    "被主人一戳，喵喵就软乎乎的喵~",
    "主人戳得喵喵有点不好意思了喵~",
    "别戳啦别戳啦，主人逗坏喵喵了喵~",
    "主人戳一下，喵喵的心就跳一下喵~",
    "喵喵刚睡醒，主人戳醒的喵！",
    "戳一下不够，主人再戳一下喵~",
    "哎呀主人，戳得喵喵痒痒的喵~",
    "被主人戳到，喵喵尾巴都翘了喵~",
    "主人再戳，喵喵就不理你了喵！",
    "主人是不是在偷偷想喵喵呀喵？",
)

# 戳一戳回应的冷却时间（秒）：同一个人/同一个群在这个间隔内连戳只回一次
_POKE_COOLDOWN_SECS = 2.5

# 被戳时"接住上一句话"的时限（秒）：戳之前最后一条消息超过这个时间就不再补回复
_POKE_STALE_SECS = 120

# 被戳后给对方开多久的活跃名单（秒）：这段时间内对方继续说话，喵喵会当作对话延续
_POKE_ACTIVE_SECS = 30

# 隔壁插件（rvc_cover 翻唱）的指令前缀。这些消息由那个插件负责回，
# 喵喵不再插嘴——否则解除限制模式下同一个「翻唱 晴天」会被两个插件各回一次。
_SIBLING_COMMANDS = ("翻唱链接", "清唱链接", "linkcover", "翻唱", "清唱", "cover", "capella")


class _GroupRef:
    """只有群号的轻量事件壳子

    合并消息 / 定时空闲回复这些路径手上没有真实 event 对象，
    但发送函数只用到 ``.group_id``，拿它顶一下就能复用同一套发送逻辑。
    """

    __slots__ = ("group_id",)

    def __init__(self, group_id):
        self.group_id = str(group_id)
# 指令与歌名之间必须有分隔符，和 rvc_cover 的 _match_command 保持同一口径，
# 否则「翻唱了个啥」这种正常说话会被当成点歌、喵喵也不回话。
_SIBLING_SEP = r"[\s\u3000\u00a0:：,，、.。!！?？~～/／|｜—–\-]"
_SIBLING_RE = re.compile(
    r"^[／/]?\s*(?:" + "|".join(re.escape(c) for c in _SIBLING_COMMANDS) + r")"
    r"(?=$|" + _SIBLING_SEP + r"|https?://|www\.)",
    re.I,
)


def _is_sibling_command(text: str) -> bool:
    """这句是不是隔壁插件的指令（交给它处理，喵喵让开）。"""
    t = (text or "").strip()
    return bool(_SIBLING_RE.match(t))


# ---- 整活：被 @ 且内容正好是「你是谁」→ 回一段原神风格的开场白 ----
_WHO_ARE_YOU_WORDS = ("你是谁", "你是谁呀", "你是谁啊", "你是谁呢", "你是谁？", "你是谁?")
_WHO_TAIL_PUNCT = "？?！!。.,，~～… \t\u3000"


def _is_who_are_you(text: str) -> bool:
    """把 @、多余空白和收尾标点去掉后，看这句是不是「你是谁」。

    只在**被 @** 时才会调用（见 on_group_message），平时群里闲聊说到「你是谁」
    不会触发——否则她会在别人互相问"你是谁"的时候突然背台词。
    """
    t = (text or "")
    # 去掉 CQ 的 @ 段、行首的 @昵称（纯文本分支里也可能残留）
    t = re.sub(r"\[CQ:at,[^\]]*\]", "", t)
    t = re.sub(r"^\s*@\S+\s*", "", t)
    t = t.strip().strip(_WHO_TAIL_PUNCT)
    return t in _WHO_ARE_YOU_WORDS


def _who_are_you_reply(group_name: str) -> str:
    """整活台词（群名按当前群动态填）"""
    name = (group_name or "").strip() or "这个"
    owner = owner_display()
    return (
        f"你说得对喵~但是喵喵是一款由{owner}开发的一款大型LLM自主聊天"
        "QQ群机器人agent喵~你将在QQ中探索一个被称作"
        f"「{name}」的幻想群聊对话框中，"
        "你可以与喵喵对话，邂逅性格各异、能力独特的群友们喵~"
        "也可以不带目的地发言水群，沉浸在充满冒泡潜水的群聊里喵~"
    )

# ---- 本地图片路径解析（OpenQQ 既没有 get_image，也不给图片 url）----
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
_image_index = {"ts": 0.0, "map": {}}


def _qq_image_roots():
    """QQ 数据根目录（Tencent Files\\<账号>\\nt_qq\\nt_data）"""
    base = str(get_qq_files_dir())
    roots = []
    try:
        if os.path.isdir(base):
            for acc in os.scandir(base):
                nd = os.path.join(acc.path, "nt_qq", "nt_data")
                if os.path.isdir(nd):
                    roots.append(nd)
    except Exception:
        pass
    return roots


def _build_image_index():
    idx = {}
    for root in _qq_image_roots():
        for dirpath, _dirnames, filenames in os.walk(root):
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() in _IMAGE_EXTS:
                    idx.setdefault(fn.lower(), os.path.join(dirpath, fn))
    return idx


def _resolve_local_image(image_file):
    """按图片文件名在 QQ 本地图片目录里找真实路径（找不到返回 None）"""
    raw = str(image_file or "").strip()
    if raw and os.path.isfile(raw):
        return raw
    name = os.path.basename(raw.replace("\\", "/")).strip()
    if not name:
        return None
    low = name.lower()
    now = time.time()
    if (not _image_index["map"]) or (now - _image_index["ts"] > 300):
        _image_index["map"] = _build_image_index()
        _image_index["ts"] = time.time()
    path = _image_index["map"].get(low)
    if path and os.path.isfile(path):
        return path
    # 刚收到的图片可能还没进索引，限频重建一次
    if now - _image_index["ts"] > 5:
        _image_index["map"] = _build_image_index()
        _image_index["ts"] = time.time()
        path = _image_index["map"].get(low)
        if path and os.path.isfile(path):
            return path
    return None

async def _ai(fn, *args, **kwargs):
    """Run a blocking (sync) AI/network call in a worker thread.

    The AI SDK clients used by this plugin are synchronous; calling them
    directly inside an async handler blocks the event loop, which starves the
    websocket reader and makes OpenQQ drop the connection on heartbeat
    timeout (60s). Offloading to a thread keeps heartbeats flowing.
    """
    return await asyncio.to_thread(fn, *args, **kwargs)


# ================================================================
# 图片搜索函数
# ================================================================

def get_luoli_picture(input_string: str, retries: int = 2):
    """萝莉图片搜索（lolicon API，国内镜像+常规图+重试，防超时）"""
    tags = input_string.split(",")
    API_URL = "https://api.lolicon.app/setu/v2"
    if isinstance(tags, str):
        tags = [tags]
    elif not isinstance(tags, list):
        return None

    params = {
        "r18": 0,
        "num": 1,
        "tag": tags,
        "size": "regular",       # 常规图，文件更小下载更快（替代original大图）
        "proxy": "i.pixiv.re",   # 国内可用镜像，替代默认不稳定的 i.pixiv.cat
    }

    for attempt in range(retries + 1):
        try:
            response = requests.get(API_URL, params=params, timeout=15)
            data = response.json()
            if "data" in data and len(data["data"]) > 0:
                # size=regular 时返回的 key 是 regular
                item = data["data"][0]
                urls = item.get("urls", {})
                pic_url = urls.get("regular") or urls.get("original")
                # 调试信息走日志（默认 info 级别不输出），不再往 stdout 打 print
                LOG.debug("[喵喵p图] API返回: title=%s, author=%s, pid=%s, url=%s",
                          item.get('title', '?'), item.get('author', '?'),
                          item.get('pid', '?'), pic_url)
                return pic_url
        except Exception as e:
            LOG.error("萝莉图片搜索失败(第%d次): %s", attempt + 1, e)
            if attempt < retries:
                continue
    return None


def random_galgame_pic() -> str:
    """随机 GalGame 表情包"""
    big = random.randint(1, 6)
    small = random.randint(1, 74)
    return f"https://sticker.kungal.com/stickers/KUNgal{big}/{small}.webp"
