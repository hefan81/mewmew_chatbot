"""
darling_chat — 猫娘 AI 聊天插件

功能:
  - 群聊 AI 回复（猫娘人设，带历史记录）
  - 图片识别（DeepSeek 视觉模型）
  - 私聊 AI 回复
  - 引用消息处理（文本 + 图片）
  - 历史记录管理
  - 喵喵p图（萝莉图片搜索）
  - 喵喵gal（随机 GalGame 图片）
"""

import os
import re
import json
import random
import asyncio
import time
import base64
import tempfile
import traceback
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

import requests
from openai import OpenAI

from ncatbot.core import registrar
from ncatbot.event.qq import GroupMessageEvent, PrivateMessageEvent
from ncatbot.plugin import NcatBotPlugin
from ncatbot.types import Image, Reply, MessageArray
from ncatbot.utils import get_log
from ncatbot.api.errors import APINotFoundError

import msg_registry

# AI 调用模块（分离自 main.py）
from .ai_client import (
    darling_chat_text,
    chat_with_tools,
    ai_judge_reminder_intent,
    ai_judge_should_reply,
    chat_with_delete_tools,
    ai_judge_image_edit,
    generate_image_edit,
    looks_hard_task,
    ai_judge_hard_task,
    fetch_link_text,
    fetch_link_page,
    web_extract_digest,
    web_search_digest,
    web_search_slang_brief,
    extract_slang_token,
    _should_keep_bare_reply,
    image_search_lookup,
    _infer_name_from_search,
    _fetch_image_bytes,
    VisualDarlingChat,
    identify_character,
    set_deep_thinking,
    deep_thinking_enabled,
    set_human_style,
    human_style_enabled,
    set_owner_info,
    set_web_search_tool,
    web_search_tool_enabled,
    DEFAULT_CHAT_MODEL,
    DEFAULT_SIMPLE_MODEL,
    DEFAULT_IMAGE_EDIT_MODEL,
    DEFAULT_PRO_CHAT_MODEL,
    DEFAULT_ARK_BASE_URL,
)
from .code_runner import CodeRunner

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
    return (
        "你说得对喵~但是喵喵是一款由开发者(10001)开发的一款大型LLM自主聊天"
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
    home = os.path.expanduser("~")
    base = os.path.join(home, "Documents", "Tencent Files")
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


# ================================================================
# 工具函数
# ================================================================

def strip_bot_prefix(text: str) -> str:
    """去掉模型自报家门式的说话人前缀：喵喵：/喵喵:/喵喵：喵喵：...

    聊天记录里我们用「喵喵：」标记 bot 发言，模型有时会照着格式把自己开头也写上。
    这里在整条开头和每个换行后的段首都裁掉它，正文里的「喵喵」不受影响。
    """
    t = (text or "").lstrip()
    while True:
        new = re.sub(r"^[ \t]*喵喵[ \t]*[:：][ \t]*", "", t, flags=re.MULTILINE)
        if new == t:
            return t
        t = new.lstrip()


def strip_echo_prefix(text: str, user_text: str = "") -> str:
    """去掉模型复读用户原话时带出的「前缀：」。

    典型情况：
    - 用户说「相当皇帝了」，模型回「w：相当皇帝了」→ 裁掉「w：」
    - 模型回「相当皇帝了：相当皇帝了」→ 裁掉开头重复的用户原话

    只处理每行开头，正文里的冒号不动。
    """
    t = text or ""
    src = (user_text or "").strip()
    if not t or not src:
        return t
    src_re = re.escape(src)
    # 先匹配「用户原话：」，再匹配「短标签： + 用户原话开头」
    echo_re = re.compile(
        r"^[ \t]*(?:"
        + src_re + r"[ \t]*[:：][ \t]*"
        r"|(?:[^\n:：]{1,30}?)[ \t]*[:：][ \t]*(?=" + src_re + r")"
        + r")"
    )
    return "\n".join(echo_re.sub("", line, count=1) for line in t.splitlines())


def extract_after_think_tag(text: str, echo_text: str = "") -> str:
    """去除深度思考内容，并裁掉模型自带的「喵喵：」前缀"""
    if '</think>' in text:
        text = text.rsplit('</think>', 1)[1].lstrip()
    text = strip_bot_prefix(text)
    if echo_text:
        text = strip_echo_prefix(text, echo_text)
    return text


def clean_cq_codes(text: str) -> str:
    """移除 CQ 码，保留纯文本；@段保留为 @QQ号，让大模型能读到@某人的信息"""
    # 先将 [CQ:at,qq=123456] 替换为 @123456
    text = re.sub(r'\[CQ:at,qq=(\d+)[^\]]*\]', r'@\1', text)
    # 再移除其他 CQ 码
    return re.sub(r'\[CQ:[^\]]*\]', '', text).strip()


def extract_links(raw: str, limit: int = 3) -> List[str]:
    """从原始消息里抠出链接（含 QQ 分享卡片的 json/xml 段）

    QQ 里分享文章/小程序时发的是 json 卡片，NcatBot 的 message.text 只拼纯文本，
    卡片整段被丢掉，模型就只看到"用户好像说了句什么"，完全不知道链接是啥。
    raw_message 里卡片是一个 ``[CQ:json,data={"app":...,"jumpUrl":"https://..."}]``，
    所以这里：先把图片/语音/文件段的 CQ 码整个删掉（它们自带图床 url，不是"链接"），
    剩下的文本里出现的 http(s) 地址都算链接，反转义后去重。
    """
    text = raw or ""
    # 图片/语音/视频/文件段里的 url 是资源地址，不是用户想让它读的链接
    text = re.sub(
        r"\[CQ:(?:image|record|video|file|mface|face)[^\]]*\]",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    links: List[str] = []
    # xml 卡片里斜杠会被转义成 \/ ，很多卡片还会用 &amp; / &#47; 转义
    text = text.replace("\\/", "/").replace("&#47;", "/").replace("&amp;", "&")
    for m in re.finditer(r"https?://[^\s\[\]\"'<>\\]+", text):
        url = m.group(0).replace("\\/", "/").replace("&amp;", "&")
        # 中文句子常常紧贴链接后面写（"…self-test.html里再做一遍这个题"），
        # 链接里不可能出现裸的中文字符，所以在第一个非 ASCII 字符处截断
        url = re.sub(r"[^\x21-\x7e].*$", "", url)
        url = url.rstrip(".,;:，。；：、)）]】}>\"'")
        if not url or url in links:
            continue
        # 卡片会同时给出缩略图、跳转地址等多个 url，只留像"文章/页面"的
        if re.search(r"\.(?:jpg|jpeg|png|gif|webp|bmp)(?:\?|$)", url, re.IGNORECASE):
            continue
        links.append(url)
    return links[:limit]


# 二次判定（小模型）说"只是闲聊"时，这些词用来保一道：
# 长消息里出现"调试/报错/帮我做一遍"这类明确指派，就不降级
_HARD_TASK_KEEP_WORDS = (
    "调试", "报错", "代码", "函数", "算法", "修复", "排查", "部署", "实现",
    "写个", "写一个", "做一遍", "跑一遍", "复现", "这道题", "这个题", "哪里错",
    "帮我改", "帮我写", "帮我做", "帮我看看", "分析一下",
)


# 「喵~」后面可以一起带走的常规标点：句读、问叹、省略号、收尾引号、右括号、破折号等。
# 这样切句后不会出现下一条消息以标点开头（例如 `喵~"` 应该整段留在上一句）。
# 注意只收"收尾类"符号：左引号（“ ‘）、左括号（( （ 【 「 《 〈）不收，
# 否则会把下一句开头的括号吞进上一句，在括号中间断开。
_MEOW_TAIL_PUNCT = (
    "!?。！？.,，、；;：:…～∽∼〰˜~·"
    "\"'”’」』）》〉）】〕]}—–-"
)


def split_into_sentences(text: str) -> List[str]:
    """按喵+波浪线分割句子，连续的波浪线作为整体不分割

    支持多种波浪线变体：~ ∽ ～ ∼ 〰 等
    规则：
    - 匹配"喵[波浪线]+"（喵后面跟一个或多个任意波浪线），在其后分割
    - "喵~"后面紧跟的常规标点（。，！？、；：… 引号 括号 破折号等）一起归到这一句
    - 连续的波浪线不会被拆成多条消息
    - 分割后每句保留末尾的喵+波浪线（以及紧随其后的标点）
    """
    # 匹配多种波浪线字符：~(ASCII) ∽(U+223D) ～(U+FF5E) ∼(U+223C) 〰(U+3030)
    # 后面紧跟的常规标点/引号/括号一起归到这一句，避免标点跑到下一条消息开头
    wave_pattern = r'喵[~∽～∼〰˜̃]+[' + re.escape(_MEOW_TAIL_PUNCT) + r']*'
    sentences = []
    last_end = 0
    for match in re.finditer(wave_pattern, text):
        end = match.end()
        sentence = text[last_end:end].strip()
        if sentence:
            sentences.append(sentence)
        last_end = end
    remaining = text[last_end:].strip()
    if remaining:
        sentences.append(remaining)
    return sentences if sentences else [text.strip()] if text.strip() else []


def ends_with_meow_wave(text: str) -> bool:
    """检测文本是否以"喵+任意波浪线"结尾（支持多种波浪线变体）"""
    return bool(re.search(r'喵[~∽～∼〰˜̃]+$', text))


def ensure_meow_tail(text: str, allow_bare: bool = False) -> str:
    """把结尾规整成恰好一个「喵~」：
    - 末尾重复的「喵~喵~」「喵～喵~」→ 只留一个
    - 波浪线全角/半角混用 → 统一成半角「喵~」
    - 只以「喵」结尾 → 补一个「~」
    - 以「喵」+ 句末标点结尾 → 「喵~」放到标点前
    - allow_bare=True 且整句为短梗/反问/代码块等不含「喵」的回复时，保持原样不强补
    - 其他 → 插在句末标点前；没有标点就直接追加
    """
    t = strip_bot_prefix(text).rstrip()
    if not t:
        return t
    wave = r"[~∽～∼〰˜̃﹏〜]"
    # 整条就是「喵喵喵~」这种跟风复读：只统一波浪线，不再追加
    if re.fullmatch(r'喵[' + r'喵\s' + wave[1:-1] + r']*', t):
        return re.sub(wave, "~", t) if re.search(wave, t) else t + "~"
    # 去掉末尾一连串的「喵+波浪线」（可能重复多次）
    stripped = re.sub(r'(?:\s*喵\s*' + wave + r'+)+\s*$', '', t)
    if stripped != t and stripped.strip():
        return stripped.rstrip() + "喵~"
    if t.endswith("喵"):
        return t + "~"
    m2 = re.match(r'^(.*喵)\s*([。！？!?…]+)$', t, re.S)
    if m2:
        return m2.group(1) + "~" + m2.group(2)
    if allow_bare and _should_keep_bare_reply(t):
        return t
    m3 = re.search(r'([。！？!?…]+)$', t)
    if m3:
        pre = t[:m3.start()].rstrip()
        if len(pre) <= 1 and "喵" not in pre:
            return t + "喵~"
        return pre + "喵~" + m3.group(1)
    return t + "喵~"


def has_reminder_intent(text: str) -> bool:
    """检测用户输入是否包含提醒意图（混合触发：命中才使用 Function Calling）

    关键词覆盖：
    - 明确提醒词：提醒、闹钟、定时、叫我、别忘了、记得叫我、到点叫我
    - 时间+动作暗示：XX分钟后、XX小时后、明天XX点、每天XX点、每周
    """
    if not text:
        return False
    # 明确的提醒意图关键词
    reminder_keywords = [
        "提醒", "闹钟", "定时", "叫我", "别忘了", "记得叫",
        "到点叫", "帮我记", "记一下", "备忘"
    ]
    for kw in reminder_keywords:
        if kw in text:
            return True
    # 时间表达 + 动作暗示（如"30分钟后叫我"、"明天8点提醒"）
    time_patterns = [
        r'\d+\s*分钟后', r'\d+\s*小时后', r'\d+\s*秒后',
        r'明天.*?点', r'今天.*?点', r'后天.*?点',
        r'每天.*?点', r'每周', r'每晚', r'每早'
    ]
    for pattern in time_patterns:
        if re.search(pattern, text):
            return True
    return False


def extract_at_user_ids(event, bot_qq: str = "10002") -> List[str]:
    """提取消息中@的人的QQ号（排除bot自己）

    用于提醒其他人功能：用户@喵喵 + @小明，创建提醒小明的闹钟
    """
    at_ids = []
    try:
        for seg in event.message:
            seg_type = getattr(seg, '_type', '') or getattr(seg, 'type', '')
            if seg_type == 'at':
                uid = str(getattr(seg, 'user_id', '') or getattr(seg, 'qq', ''))
                if uid and uid != bot_qq and uid not in at_ids:
                    at_ids.append(uid)
    except Exception as e:
        LOG.error(f"提取@用户失败: {e}")
    return at_ids


# ================================================================
# 定时提醒管理器
# ================================================================

class ReminderManager:
    """定时提醒/闹钟管理器

    支持：
    - 相对时间（30分钟后、2小时后）
    - 绝对时间（明天早上8点、今天晚上10点）
    - 重复提醒（每天、每周X）
    - 持久化存储（JSON文件），重启后自动恢复
    """

    def __init__(self, data_dir: str, api_client=None):
        self.data_dir = data_dir
        self.api = api_client
        self.reminders_file = os.path.join(data_dir, "reminders.json")
        self.reminders: List[Dict] = []
        self._tasks = set()
        # 提醒id -> task 映射，用于按id去重调度（防止重启/重复调度导致同一提醒触发多次）
        self._task_map: Dict[str, asyncio.Task] = {}
        self.on_trigger_callback = None  # 提醒触发后的回调，参数为被提醒的user_id
        self._load()

    def _load(self):
        """从 JSON 文件加载提醒"""
        try:
            if os.path.exists(self.reminders_file):
                with open(self.reminders_file, "r", encoding="utf-8") as f:
                    self.reminders = json.load(f)
                LOG.info(f"提醒管理器: 已加载 {len(self.reminders)} 条提醒")
        except Exception as e:
            LOG.error(f"提醒管理器: 加载失败 {e}")
            self.reminders = []

    def _save(self):
        """保存提醒到 JSON 文件"""
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(self.reminders_file, "w", encoding="utf-8") as f:
                json.dump(self.reminders, f, ensure_ascii=False, indent=2)
        except Exception as e:
            LOG.error(f"提醒管理器: 保存失败 {e}")

    def set_api(self, api_client):
        """设置 API 客户端（用于发送提醒消息）"""
        self.api = api_client

    async def restore_reminders(self):
        """重启后恢复未触发的提醒，重新调度"""
        now = time.time()
        active = []
        # 取消所有已调度的task，防止旧任务残留导致同一提醒触发多次
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        self._task_map.clear()
        for r in self.reminders:
            if r.get("trigger_time", 0) > now:
                active.append(r)
                self._schedule_reminder(r)
            elif r.get("repeat_rule", "none") != "none":
                # 已过期但有重复规则，计算下一次
                self._reschedule_recurring(r)
                active.append(r)
        self.reminders = active
        self._save()
        LOG.info(f"提醒管理器: 恢复调度 {len(active)} 条提醒")

    def create_reminder(self, trigger_time: float, content: str,
                         user_id: str, group_id: str = "",
                         repeat_rule: str = "none",
                         repeat_weekday: int = -1,
                         is_private: bool = False) -> Dict:
        """创建提醒

        Args:
            trigger_time: 触发时间戳（Unix时间戳）
            content: 提醒内容
            user_id: 要@的用户QQ号
            group_id: 群号
            repeat_rule: none/daily/weekly
            repeat_weekday: 0-6（周一到周日，仅weekly时有效）
        """
        reminder = {
            "id": f"{int(time.time() * 1000)}_{random.randint(1000, 9999)}",
            "trigger_time": trigger_time,
            "content": content,
            "user_id": str(user_id),
            "group_id": str(group_id),
            "repeat_rule": repeat_rule,
            "repeat_weekday": repeat_weekday,
            "is_private": is_private,
            "created_at": time.time()
        }
        self.reminders.append(reminder)
        self._save()
        self._schedule_reminder(reminder)
        LOG.info(f"提醒管理器: 创建提醒 id={reminder['id']}, "
                 f"触发时间={datetime.fromtimestamp(trigger_time).strftime('%Y-%m-%d %H:%M:%S')}, "
                 f"内容={content[:30]}, 重复={repeat_rule}")
        return reminder

    def list_reminders_for_user(self, user_id: str, group_id: str = "", is_private: bool = False) -> List[Dict]:
        """获取某用户在当前会话下的提醒列表

        - 群聊：匹配 group_id 相同的群聊提醒
        - 私聊：匹配该用户的私聊提醒
        """
        result = []
        for r in self.reminders:
            if str(r.get("user_id", "")) != str(user_id):
                continue
            if is_private:
                if r.get("is_private", False):
                    result.append(r)
            else:
                if not r.get("is_private", False) and str(r.get("group_id", "")) == str(group_id):
                    result.append(r)
        return result

    def list_reminders_for_group(self, group_id: str) -> List[Dict]:
        """获取当前群中所有提醒（不按用户过滤，用于删除时选择）

        包括用户帮别人设置的提醒，让用户能删除任何群内提醒
        """
        result = []
        for r in self.reminders:
            if not r.get("is_private", False) and str(r.get("group_id", "")) == str(group_id):
                result.append(r)
        return result

    def format_reminders(self, reminders: List[Dict]) -> str:
        """格式化提醒列表，供 AI 阅读"""
        if not reminders:
            return "（该用户当前没有任何已设置的提醒）"
        lines = []
        for r in reminders:
            t = datetime.fromtimestamp(r["trigger_time"]).strftime("%Y-%m-%d %H:%M:%S")
            repeat = r.get("repeat_rule", "none")
            target = r.get("user_id", "?")
            lines.append(f"[id={r['id']}] 提醒对象QQ={target} 触发时间={t} 内容={r['content']} 重复={repeat}")
        return "\n".join(lines)

    def delete_reminder_by_id(self, reminder_id: str) -> Optional[Dict]:
        """按ID删除提醒，返回被删除的提醒；未找到返回 None"""
        for r in self.reminders:
            if r["id"] == reminder_id:
                self.reminders.remove(r)
                self._save()
                LOG.info(f"提醒管理器: 已删除提醒 id={reminder_id}, 内容={r.get('content','')[:30]}")
                return r
        return None

    def _schedule_reminder(self, reminder: Dict):
        """调度单个提醒（按提醒id去重：同一提醒只保留一个task，防止重复触发）"""
        rid = reminder.get("id", "")
        # 取消该提醒已存在的旧task，避免重复调度导致同一瞬间触发多次
        old_task = self._task_map.get(rid)
        if old_task and not old_task.done():
            old_task.cancel()
        task = asyncio.create_task(self._run_reminder(reminder))
        self._task_map[rid] = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

        def _cleanup(t, r=rid):
            # 仅当map里还是这个task时才删除，避免误删重新调度后的新task
            if self._task_map.get(r) is t:
                self._task_map.pop(r, None)
        task.add_done_callback(_cleanup)

    async def _run_reminder(self, reminder: Dict):
        """运行单个提醒任务"""
        try:
            wait_seconds = reminder["trigger_time"] - time.time()
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)

            # 触发提醒
            if self.api:
                if reminder.get("is_private", False):
                    # 私聊提醒：直接发送文本
                    message = [{"type": "text", "data": {"text": f"提醒你：{reminder['content']}喵~"}}]
                    try:
                        await self.api.qq.messaging.send_private_msg(reminder["user_id"], message)
                        LOG.info(f"提醒管理器: 已触发私聊提醒 id={reminder['id']}, 内容={reminder['content'][:30]}")
                        # 触发回调：将被提醒的人加入活跃名单
                        if self.on_trigger_callback:
                            try:
                                self.on_trigger_callback(reminder["user_id"], None)
                            except Exception as cb_e:
                                LOG.error(f"提醒触发回调失败: {cb_e}")
                    except Exception as e:
                        LOG.error(f"提醒管理器: 发送私聊提醒失败 {e}")
                else:
                    # 群聊提醒：@用户并发送内容
                    message = [
                        {"type": "at", "data": {"qq": reminder["user_id"]}},
                        {"type": "text", "data": {"text": f" 提醒你：{reminder['content']}喵~"}}
                    ]
                    try:
                        # 多条提醒同时触发时，加小随机延迟避免被限流
                        await asyncio.sleep(random.uniform(0.2, 0.8))
                        await self.api.qq.messaging.send_group_msg(reminder["group_id"], message)
                        LOG.info(f"提醒管理器: 已触发群聊提醒 id={reminder['id']}, 内容={reminder['content'][:30]}")
                        # 触发回调：将被提醒的人加入活跃名单（1分钟内无需@即可聊天）
                        if self.on_trigger_callback:
                            try:
                                self.on_trigger_callback(reminder["user_id"], reminder.get("group_id"))
                            except Exception as cb_e:
                                LOG.error(f"提醒触发回调失败: {cb_e}")
                    except Exception as e:
                        LOG.error(f"提醒管理器: 发送群聊提醒失败 {e}")

            # 处理重复提醒
            if reminder.get("repeat_rule", "none") != "none":
                self._reschedule_recurring(reminder)
            else:
                # 一次性提醒，触发后按对象引用删除（不按ID，避免误删同ID的其他提醒）
                if reminder in self.reminders:
                    self.reminders.remove(reminder)
                self._save()

        except asyncio.CancelledError:
            pass
        except Exception as e:
            LOG.error(f"提醒管理器: 运行提醒失败 {e}")

    def _reschedule_recurring(self, reminder: Dict):
        """重新调度重复提醒"""
        now = datetime.now()
        rule = reminder.get("repeat_rule", "none")

        if rule == "daily":
            # 每天同一时间
            next_trigger = datetime.fromtimestamp(reminder["trigger_time"]) + timedelta(days=1)
            # 如果已经过了今天的时间，就设为明天
            if next_trigger <= now:
                next_trigger = now.replace(hour=next_trigger.hour, minute=next_trigger.minute, second=0) + timedelta(days=1)
            reminder["trigger_time"] = next_trigger.timestamp()

        elif rule == "weekly":
            # 每周同一天
            weekday = reminder.get("repeat_weekday", -1)
            if weekday < 0:
                # 没有指定星期，用创建时的星期
                weekday = datetime.fromtimestamp(reminder.get("created_at", time.time())).weekday()
            next_trigger = datetime.fromtimestamp(reminder["trigger_time"]) + timedelta(weeks=1)
            reminder["trigger_time"] = next_trigger.timestamp()

        self._save()
        # 先解除当前已运行task的映射（避免cancel自己/误删新task），再重新调度
        self._task_map.pop(reminder.get("id", ""), None)
        self._schedule_reminder(reminder)
        LOG.info(f"提醒管理器: 重复提醒已重新调度 id={reminder['id']}, "
                 f"下次={datetime.fromtimestamp(reminder['trigger_time']).strftime('%Y-%m-%d %H:%M:%S')}")


# ================================================================
# 解除限制模式 · 手动控制文件
# ================================================================
# 放在插件数据目录下（<repo>\NcatBot\data\darling_chat\unlimited_control.yaml），
# 主人可以直接用记事本改：改完保存，下一条群消息就会按新值判断（不用重启）。
_UNLIMITED_CONTROL_NAME = "unlimited_control.yaml"

_UNLIMITED_CONTROL_HEADER = """\
# ==============================================================
# 解除限制模式 · 手动控制文件
# --------------------------------------------------------------
# 怎么用：
#   1) 用记事本改下面两处，保存（Ctrl+S）即可
#   2) 不用重启 bot：下一次有群消息进来时会自动重新读这个文件
#   3) 想确认有没有生效，看 _run\\ncatbot.log 里的
#      「[解除限制] 读到控制文件：默认=...」这一行
#
# default: 没有在 groups 里单独列出的群，默认是否解除限制
#          false = 限制模式（只在被 @ / 叫「喵喵」/ 活跃期时回话）  ← 推荐
#          true  = 解除限制（所有消息都由 bot 自己判断要不要接）
#
# groups : 按群单独指定（覆盖 default）。键是群号，记得用英文引号包起来，
#          value 写 true（开）或 false（关）。
#          不知道群号？在群里发「解除限制状态」看不出群号的话，
#          看日志里 [群消息] 括号里的数字，或者启动日志的群号列表。
#
# 想一次全关：把 default 写 false，然后把 groups 里所有值都写 false。
# 想一次全开：把 default 写 true，groups 整个删掉（或都写 true）。
#
# 注意：在群里用「解除限制 / 关闭解除限制」命令开关时，
#       这个文件会被自动重写（注释会保留，格式可能被整理）。以文件为准。
# ==============================================================
"""


# ================================================================
# 插件主类
# ================================================================

class DarlingChatPlugin(NcatBotPlugin):
    name = "darling_chat"
    version = "1.6.42"
    author = "NcatBot"
    description = "猫娘 AI 聊天插件 — 群聊/私聊 AI 回复、图片识别、历史记录、引用消息、p图/gal、图生图"

    async def on_load(self):
        self.init_defaults({
            "deepseek_base_url": "",
            "deepseek_api_key": "",
            # 图生图仍然走火山方舟（百炼那边没有 seedream），单独配一套 key
            "ark_base_url": "https://ark.cn-beijing.volces.com/api/v3",
            "ark_api_key": "",
            "bad_id": "",
            "good_id": "",
            # 主人的群昵称：写进提示词的关系层（只影响称呼/亲疏，不影响说话风格）
            "owner_name": "开发者",
            "history_limit": 30,
            "history_max_chars": 3000,
            # 聊天记录策略（前缀缓存友好版）：一直往后追加，超过 history_trim_at 字才裁剪，
            # 裁完只留最后 history_keep_chars 字。这样绝大多数请求的历史前缀完全不变，能命中缓存。
            "history_trim_at": 15000,
            "history_keep_chars": 3000,
            # 启动时把每个会话的历史裁到这么短（0=关闭）。缓存过夜会失效，
            # 当天第一次请求历史越短越省；之后照常往后追加，不影响稳态命中。
            "history_startup_trim": 1500,
            # 距上次聊天不到这么多秒就跳过启动裁剪（防止改代码热重载时把当天上下文切碎）
            "history_startup_trim_min_gap": 600,
            "vision_model": "qwen3-vl-plus",
            # 认角色 / 精认识图用的模型（百炼这边直接上 VL 模型）
            "vision_model_pro": "qwen3-vl-plus",
            # 看图分辨率：非引用图压小一点（省 token、回得快），够看懂就行；
            # 引用图往往是贴纸/立绘/截图，需要看清细节，单独给一档。
            "image_max_side_small": 448,
            "image_max_side_quote": 768,
            # 解除限制模式：新群默认是否开启（实际开关按群持久化在 data["unlimited_groups"]）
            "unlimited_mode_default": False,
            # 解除限制模式的发言节奏：不再用随机概率硬卡，而是把"最近说了几次话"告诉模型，
            # 由它自己判断该不该开口（超出建议频率时提示词会让它闭嘴，除非有人明确找它）
            "unlimited_budget_enabled": True,
            "unlimited_budget_10min": 14,   # 10 分钟内建议的最多发言次数
            "unlimited_budget_1min": 3,     # 1 分钟内建议的最多发言次数
            "unlimited_reply_more": True,   # 判定放宽：拿不准就接一句（换 qwen 后发言明显变少）
            # 硬兜底：万一模型无视提示词，超过这个倍数就直接不发（防止刷屏失控）
            "unlimited_budget_hard_mult": 2.0,
            # 旧的"概率节流"参数（已停用，仅保留配置兼容；现在改由提示词约束）
            "unlimited_reply_rate": 0.55,       # 已停用
            "unlimited_tech_reply_rate": 0.08,  # 已停用
            "unlimited_min_gap": 15,            # 两次主动接话的最小间隔（秒）
            # 全局发言间隔：同一个群里喵喵两次"主动发言"至少隔这么多秒（被动接话/续聊都算）。
            # 被 @ 或者叫"喵喵"属于明确叫它，不受这个限制。默认 15 秒。
            "reply_min_gap": 15,
            # 解除限制模式下的图片消息：信息量大，默认开深度思考再评价；
            # 没上下文的图先判"卖萌还是想被评价"，卖萌的不回
            "unlimited_image_thinking": True,
            "unlimited_image_judge": True,
            # 戳一戳回话池（留空则用代码里的 DEFAULT_POKE_REPLIES）
            "poke_replies": list(DEFAULT_POKE_REPLIES),
            # 深度思考：主回复（聊天 / 提醒工具 / 看图）先思考再回答；
            # 判定类小请求（要不要接话、要不要建提醒）始终关思考，保证响应快
            "deep_thinking": True,
            # 智能分流：True=只对"问事/写代码/算题"这类消息开思考，闲聊仍秒回；
            # False=每条回复都先思考（更聪明，但群里首字延迟 8~10 秒）
            "deep_thinking_smart": True,
            # 纯图片消息延迟处理：只发图、不配字时先攒着不回复，
            # 等下一条消息来了再"连图带话"一起看（否则群里每张图都要回一句，太吵）
            "pending_image_ttl": 120,     # 图最多攒多久（秒），过期就丢掉、不再回复
            "pending_image_max": 3,       # 同一批最多攒几张
            # 攒着的图在后台先描述一遍（存进缓存并回填历史），
            # 这样连发多张时模型也知道后面几张是什么，历史里也不只是 "[图片]"
            "pending_image_describe": True,
            "pending_image_describe_max": 3,
            # 引用图片 + 「帮我改成…」→ 图生图（doubao-seedream-5-5）
            # 只有"引用了图 + 明确要改图"才走这里；判定命中就直接出图、发图、再回一句话
            "image_edit_enabled": True,
            "image_edit_model": "doubao-seedream-5-5-261028",
            # 出图尺寸：1K / 1.5K / 2K 或 宽x高。程序会按参考图比例换算成显式
            # 宽高并封顶 2,600,000 像素，确保落在官方 P<=2.61M 的最低价档
            "image_edit_size": "1K",
            # 关掉右下角的「AI生成」水印（False = 不带水印，官方参数 watermark）
            "image_edit_watermark": False,
            # 判定"是不是要改图"用的模型，留空则用主回复模型（判定类永远关思考）
            "image_edit_judge_model": "",
            # 图生图超时（秒）：seedream 一张图通常 10~40 秒，2K 或者排队时会久一点
            "image_edit_timeout": 180,
            # 一次改图最多送几张参考图（用户连发多张时用得上，官方上限 10 张；
            # 每多一张都要多传一次 base64，4 张兼顾"够用"和"别太慢太贵"）
            "image_edit_max_refs": 4,
            # 表情包：模型在回复里单独写一行 [表情包:名字] 就会真的发一张出去
            # 名字就是 meme_dir 里的文件名（不含扩展名），比如 害羞 / 生气 / 写代码
            "meme_enabled": True,
            # 表情包目录，留空用插件自带的 meme/ 目录（现在放了 11 张）
            "meme_dir": "",
            # 频控：同一会话（每个群 / 每个私聊各自算）1 分钟最多 1 张、10 分钟最多 5 张
            "meme_max_per_minute": 1,
            "meme_max_per_10min": 5,
            # 认角色：要不要联网确认。always=每次都搜（默认）。
            # 新角色（新番/新游，比如原神 7.0 的沃雅妮莎）靠模型记忆必然瞎猜——
            # 实测同一张「沃爱你」表情包不搜时给出阮·梅/伊涅芙/菈乌薇三个错误答案。
            "image_identify_search": "always",
            # 投票次数：>1 时多温度并发取多数（慢一倍，群里一般不需要）
            "image_identify_vote": 1,
            # 图搜图补正：千问 Responses 的 image_search 工具能反查相似图，标题里常直接
            # 写着角色名（实测「沃爱你」那张搜到 10 条标题，认出 沃雅妮莎/原神）。
            # 但它在这条网关链路上很慢（35~200 秒）且偶发超时，**不能挡在回复前面**，
            # 所以做成"先按视觉结果回复，搜到了再补一句"。0 = 关掉。
            "image_identify_image_search": True,
            "image_identify_search_timeout": 240,
            # 图搜结果保留几条：0 = 不限（工具计费是按"每次调用"，跟张数无关）。
            # 想让输入 token 少一点可以填 3，只留最相似的前 3 条标题
            "image_identify_search_results": 0,
            # 复读：两个不同的人连着发同一条纯文本时复读一遍
            "repeat_enabled": True,
            "repeat_cooldown": 5,         # 同一个群两次复读间隔（秒）
            # 人类聊天风格：不认真答题、接话离谱、跟风刷屏，遇到不认识的
            # 小短句/缩写先联网搜含义（风格内容在 ai_client.HUMAN_QQ_STYLE）
            "human_style": True,
            # 困难任务（写代码/报错排查/长推理/贴代码块）改用 pro 模型并强制开思考，
            # 超时给到 15 分钟、输出 token 给到 3 万，足够长推理/长代码
            "hard_task_pro": True,
            "hard_task_pro_model": "qwen3.8-flash",
            "hard_task_timeout": 900,
            "hard_task_max_tokens": 32768,
            # 关键词粗筛（"架构""代码"这类词闲聊里也常见）容易误判，
            # 命中后再让 qwen3.6-flash 确认一次："换了新架构感觉怎么样"→闲聊
            "hard_task_judge": True,
            "hard_task_judge_model": "qwen3.6-flash",
            # 链接正文：用户分享链接时在本地抓正文垫进 prompt（不走方舟）
            # lite 只给 1200 字、pro 给 6000 字，避免把上下文吃满
            "link_read_enabled": True,
            "link_read_max_links": 2,
            "link_read_lite_chars": 1200,
            "link_read_pro_chars": 6000,
            "link_read_timeout": 10,
            # 本地抓不到（JS 页/需登录/PDF/导航壳子）时，改用千问 web_extractor 兜底
            # 兜底慢（实测 4~25 秒/次）且要开思考，所以只在本地方案判定失败时才用
            "link_read_tool_fallback": True,
            "link_read_tool_timeout": 120,
            # 接梗：整条消息只有一串看不懂的缩写（如 kskbl）时，先查出圈内语境与配套黑话（带 24h 缓存），
            # 再让主回复关掉思考秒回，避免模型进思考链后变成"X是吧"答题腔。
            "slang_search_enabled": True,
            "slang_search_timeout": 45,
            "slang_search_deterministic": True,
            # 本地埋梗表：用户发的梗命中表项时，把对应接法作为参考垫进 prompt，不额外联网
            "slang_reply_enabled": True,
            "slang_reply_table_path": "",
            # 主聊天是否给模型挂 web_search 工具（关掉就退回 chat/completions 的 enable_search）
            "web_search_tool": True,
        })
        set_deep_thinking(
            bool(self.get_config("deep_thinking")),
            smart=bool(self.get_config("deep_thinking_smart")),
        )
        set_human_style(bool(self.get_config("human_style")))
        set_owner_info(str(self.get_config("owner_name") or "开发者"),
                       str(self.get_config("good_id") or ""))
        set_web_search_tool(bool(self.get_config("web_search_tool", True)))
        LOG.info("[联网] 主聊天搜索工具%s（配置项 web_search_tool）",
                 "已挂载，由模型自己决定搜不搜" if web_search_tool_enabled() else "关闭")
        LOG.info("[聊天风格] 人类QQ风格已%s（配置项 human_style）",
                 "开启" if human_style_enabled() else "关闭")
        LOG.info("[深度思考] 主回复已%s（配置项 deep_thinking / deep_thinking_smart）",
                 "开启（智能分流）" if deep_thinking_enabled() else "关闭")
        LOG.info("[解除限制模式] 发言节奏: 10 分钟建议 ≤%s 次、1 分钟建议 ≤%s 次（硬兜底 ×%s），"
                 "超出时由模型自己决定闭嘴；被点名/被问问题可以突破",
                 self.get_config("unlimited_budget_10min"),
                 self.get_config("unlimited_budget_1min"),
                 self.get_config("unlimited_budget_hard_mult"))
        if "chat_history" not in self.data:
            self.data["chat_history"] = {}
        # 活跃会话字典：(group_id, user_id) -> 过期时间戳（30秒会话窗口）
        # 按群区分：同一个用户在A群触发活跃，不影响B群（避免跨群误触发）
        self.active_sessions: Dict[tuple, float] = {}
        # 图片识别CD：user_id -> 上次识别时间戳（5秒内同一用户只识别一次，防刷屏浪费token）
        self.last_image_describe_time: Dict[str, float] = {}
        # 群聊最后一条消息：group_id -> {"user_id": str, "text": str, "time": float}
        # 用于用户先提要求再@喵喵时，拼接上一条消息作为用户输入
        self.last_group_msg: Dict[str, dict] = {}
        # 活跃期消息合并缓冲：group_id -> {"uid": str, "texts": list[str], "task": asyncio.Task}
        # 用户常把一句话拆成多条消息，活跃期内先合并（防抖窗口）再一次性处理
        self._pending_group_msgs: Dict[str, dict] = {}
        # 活跃期防抖窗口（秒）：窗口内同用户消息合并，窗口结束才处理
        self._merge_window_secs = 3.0
        # 聊天冷却时间：user_id -> 上次聊天时间戳（活跃期用户5秒冷却，防刷屏；@触发不受限）
        self.last_chat_time: Dict[str, float] = {}
        # 解除限制模式：group_id -> {"since": 开启时间, "by": 操作人QQ}，持久化在 data["unlimited_groups"]
        # 开启后该群里所有消息都由 AI 自主判断要不要接话（不再要求 @ 或"喵喵"前缀）
        if not isinstance(self.data.get("unlimited_groups"), dict):
            self.data["unlimited_groups"] = {}
        # 手动控制文件 unlimited_control.yaml：不存在就按当前状态生成一份，
        # 之后"哪个群解除限制"以这个文件为准（主人可以随时用记事本改，保存即生效）
        self._control_cache = None
        self._control_mtime = -1.0
        self._ensure_control_file()
        _ctl = self._unlimited_state()
        if _ctl is not None:
            LOG.info("[解除限制] 控制文件：%s（默认=%s）",
                     self._control_file(), "解除限制" if _ctl[0] else "限制模式")
        # 顺手把群名写进控制文件当注释（后台做，别拖慢启动）
        # 群名缓存：整活台词要按当前群名念（一次取到就一直用，群改名重启即可）
        self._group_name_cache: Dict[str, str] = {}
        try:
            self._annotate_task = asyncio.create_task(self._annotate_control_file())
        except Exception:
            pass
        _known_groups = set(self._unlimited_groups().keys())
        if _ctl is not None:
            _known_groups |= set(_ctl[1].keys())
        # 启动时把开关读回来（重启不丢），并把生效/受限的群打印出来方便排查
        _restored_unlimited = sorted(g for g in _known_groups if self._is_unlimited(g))
        LOG.info("[解除限制模式] 已恢复 %d 个群的设置：%s",
                 len(_restored_unlimited),
                 ", ".join(_restored_unlimited) or "无")
        _restricted = sorted(g for g in _known_groups if g not in _restored_unlimited)
        if _restricted:
            LOG.info("[解除限制模式] 其余 %d 个群处于限制模式（只在被@/叫名字/活跃期时回话）：%s",
                     len(_restricted), ", ".join(_restricted))
        # 判定进行中的群：避免同一条消息被并发触发多次判定
        self._unlimited_pending: Dict[str, bool] = {}
        # 解除限制模式下的群级回复冷却：group_id -> 上次回复时间戳（防止连环刷屏）
        self._unlimited_last_reply: Dict[str, float] = {}
        # 戳一戳回应冷却：会话键 -> 上次回应时间戳（防止被人按住狂戳刷屏）
        self._poke_last_reply: Dict[str, float] = {}
        # 群聊的最后一次 bot 发言时间：gid -> 时间戳（判断"上一句话是不是 bot 说的"）
        self._bot_last_reply: Dict[str, float] = {}
        # 本轮发言名额：gid -> 决定要回的那一刻（防止两条消息同时进来都通过间隔检查）
        self._speak_slot: Dict[str, float] = {}
        # 正在生成中的会话：gid/uid -> 本次开始处理的时间
        # 前 _INFLIGHT_EXCLUSIVE 秒不接同一会话的新消息，超过就允许别的对话并发进来
        self._inflight: Dict[str, float] = {}
        # 困难任务的"喵喵在想…"提醒任务：会话键 -> asyncio.Task
        self._progress_tasks: Dict[str, Any] = {}
        # 表情包发送记录：会话键 -> [时间戳...]（1 分钟 1 张、10 分钟 5 张的频控）
        self._meme_sent: Dict[str, list] = {}
        # 图搜补正：gid -> 上次启动后台图搜的时间戳（同一群 60 秒内只跑一次）
        self._isearch_pending: Dict[str, float] = {}
        # 喵喵在每个群的发言时刻（近 10 分钟）：gid -> [时间戳...]
        # 用来把"我最近说了几次话"喂给模型，让它自己拿捏开口频率
        self._speech_times: Dict[str, list] = {}
        # 每个用户最近说过的话（键 "gid:uid"）：给"看图"提供这个人的上下文
        self._user_recent: Dict[str, list] = {}
        # 复读功能：group_id -> 上次复读时间戳（5秒CD）
        self.last_repeat_time: Dict[str, float] = {}
        # 复读功能：group_id -> 上一条用户消息 {"text": str, "uid": str}（用于检测连续两条相同）
        self.last_user_msg_text: Dict[str, dict] = {}
        # 纯图片暂存：group_id -> {"user_id","name","images":[...],"time":ts}
        # 只发图不配字的消息不立刻回，等这个群的下一条消息再连图带话一起处理
        self._pending_image: Dict[str, dict] = {}
        # 暂存图片的后台描述任务：group_id -> asyncio.Task（同群同时只跑一个）
        self._pending_desc_tasks: Dict[str, "asyncio.Task"] = {}
        # 图片描述缓存：url/file -> 一句话描述（攒图时后台生成，取用时直接用）
        self._img_desc_cache: Dict[str, str] = {}
        # 群成员缓存：gid -> {"time": 时间戳, "members": {qq: 昵称}}（10分钟刷新）
        self._group_members_cache: Dict[str, dict] = {}
        # 引用消息本地缓存：message_id -> {"message": [段dict], "raw_message": str, "user_id": str, "time": float}
        # OpenQQ 未实现 get_msg，引用回复只能靠本地缓存还原被引用的内容
        self._msg_cache: "OrderedDict[str, dict]" = OrderedDict()
        self._msg_cache_max = 800
        self._msg_cache_ttl = 3600.0
        # 代码运行器（多轮交互 + 大模型意图识别 + 自动输入生成）
        _cr_base = str(self.get_config("deepseek_base_url") or "")
        _cr_key = str(self.get_config("deepseek_api_key") or "")
        self.code_runner = CodeRunner(_cr_base, _cr_key) if (_cr_base and _cr_key) else None
        # 初始化提醒管理器
        reminder_dir = os.path.join("plugins", "darling_chat", "data")
        os.makedirs(reminder_dir, exist_ok=True)
        self.reminder_manager = ReminderManager(reminder_dir)
        self.reminder_manager.set_api(self.api)
        # 设置提醒触发回调：被提醒的人加入1分钟活跃名单
        self.reminder_manager.on_trigger_callback = self._activate_user_for_reminder
        # 恢复未触发的提醒
        await self.reminder_manager.restore_reminders()
        # 初始化最后一条已记录消息时间戳（用于启动时补录离线消息）
        if "last_history_time" not in self.data:
            self.data["last_history_time"] = {}
        # 启动时补录bot关闭期间的群聊消息（图片直接标记[图片]，不调用视觉模型）
        await self._recover_offline_messages()
        # 补录完再裁一次：保证今天第一次请求的前缀足够短（缓存过夜就失效了）
        self._trim_histories_on_startup()
        LOG.info("DarlingChat 插件已加载")

    def _trim_histories_on_startup(self) -> None:
        """启动时把所有会话的聊天记录裁到 history_startup_trim 字（默认 1500）

        为什么这么做：网关的前缀缓存活不过一夜，第二天第一次请求必然全量重算，
        历史越长这一次越贵。启动时先把历史裁短，冷启动的那一两条请求就便宜，
        之后照常只往后追加、不影响稳态命中。
        """
        try:
            limit = int(self.get_config("history_startup_trim") or 0)
        except Exception:
            limit = 1500
        if limit <= 0:
            LOG.info("[历史] 启动裁剪已关闭（history_startup_trim=0）")
            return
        limit = max(300, limit)
        # 刚重启（比如改代码触发重载）就跳过，免得把当天还热乎的上下文切碎；
        # 只有真的隔了一段时间（默认 10 分钟以上）没说话，才算"新的一天第一次启动"。
        try:
            min_gap = int(self.get_config("history_startup_trim_min_gap") or 600)
        except Exception:
            min_gap = 600
        last_times = self.data.get("last_history_time") or {}
        if min_gap > 0 and isinstance(last_times, dict) and last_times:
            newest = max([float(v or 0) for v in last_times.values()] or [0])
            idle = time.time() - newest
            if 0 <= idle < min_gap:
                LOG.info("[历史] 距上次聊天仅 %.0f 秒（< %d 秒），像是改代码重载，跳过启动裁剪",
                         idle, min_gap)
                return
        hist = self.data.get("chat_history") or {}
        trimmed = 0
        saved = 0
        for gid in list(hist.keys()):
            text = hist.get(gid) or ""
            if len(text) <= limit:
                continue
            cut = text[-limit:]
            nl = cut.find("\n")
            if 0 < nl < 200:
                cut = cut[nl + 1:]  # 别把半句话留在开头
            cut = cut.lstrip("\n")
            saved += len(text) - len(cut)
            hist[gid] = cut
            trimmed += 1
        if trimmed:
            self._save_data()
        LOG.info("[历史] 启动裁剪：%d 个会话裁到 %d 字，共省下 %d 字", trimmed, limit, saved)

    def _activate_user_for_reminder(self, user_id: str, group_id=None):
        """闹钟提醒触发后，将被提醒的人加入1分钟活跃名单（仅群聊）

        被提醒的人在1分钟内和喵喵聊天无需@即可触发（在该提醒所属的群里）。
        私聊提醒不激活活跃名单（私聊无需活跃窗口）。
        """
        uid = str(user_id)
        if group_id is None:
            return
        gid = str(group_id)
        self.active_sessions[(gid, uid)] = time.time() + 60  # 1分钟活跃窗口
        LOG.info(f"提醒活跃: 用户 {uid} 已在群 {gid} 加入1分钟活跃名单（闹钟提醒触发）")

    def _save_data(self) -> None:
        """原子保存 data.json（覆盖框架默认实现）

        框架默认直接 json.dump 覆盖原文件：如果进程正好在写盘时被结束时
        （比如强杀/关窗口），会留下半截 JSON，下次启动读不出来就退化成 {}，
        于是解除限制模式的开关、聊天历史一起"消失"。这里改成
        写临时文件 → fsync → os.replace 原子替换，任何时刻中断都不会破坏原文件。
        """
        try:
            self.workspace.mkdir(exist_ok=True, parents=True)
            path = str(self._data_path)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as e:
            LOG.error("保存插件数据失败: %s", e)

    # ----------------------------------------------------------
    # 离线消息补录（启动时恢复bot关闭期间的群聊记录）
    # ----------------------------------------------------------

    def _parse_history_msg_text(self, msg_segments: list) -> str:
        """将历史消息中的 dict 格式消息段转换为可读文本
        图片直接标记[图片]，不调用视觉模型（启动时节约token）
        """
        parts = []
        for seg in msg_segments:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type", "")
            if seg_type == "text":
                text = seg.get("text", "")
                if text:
                    parts.append(text)
            elif seg_type == "at":
                qq = seg.get("qq", "") or seg.get("user_id", "")
                parts.append(f"@{qq}")
            elif seg_type == "reply":
                parts.append("[回复]")
            elif seg_type == "image":
                parts.append("[图片]")
            elif seg_type == "record":
                parts.append("[语音]")
            elif seg_type == "video":
                parts.append("[视频]")
            elif seg_type == "file":
                file_name = seg.get("file_name", "") or seg.get("file", "")
                parts.append(f"[文件:{file_name}]" if file_name else "[文件]")
            elif seg_type == "face":
                parts.append("[表情]")
            elif seg_type == "forward":
                parts.append("[合并转发]")
            elif seg_type in ("json", "xml"):
                parts.append("[卡片消息]")
            elif seg_type == "node":
                parts.append("[合并转发节点]")
            else:
                if seg_type:
                    parts.append(f"[{seg_type}]")
        result = "".join(parts).strip()
        return result if result else "[非文本消息]"

    @staticmethod
    def _msg_field(obj, key: str, default=None):
        """兼容 dict / NapCatModel 两种消息对象取值（协议端实现不同，字段形态也不同）"""
        if obj is None:
            return default
        if isinstance(obj, dict):
            value = obj.get(key, default)
        else:
            value = getattr(obj, key, None)
            if value is None and hasattr(obj, "get"):
                try:
                    value = obj.get(key, default)
                except Exception:
                    value = default
            if value is None:
                value = default
        return default if value is None else value

    @staticmethod
    def _seg_field(seg, key: str, default=None):
        """兼容 dict / pydantic 消息段 取值。

        消息段里 url / file 这类字段有时是 None（比如纯 file 段没有 url），
        所以这里只在"确实取到非 None"时才返回，否则继续往下兜底。
        """
        if seg is None:
            return default
        if isinstance(seg, dict):
            value = seg.get(key, default)
            return default if value is None else value
        value = getattr(seg, key, None)
        if value is not None:
            return value
        # pydantic 段把额外字段放在 model_extra / _data 里
        for attr in ("model_extra", "_data"):
            extra = getattr(seg, attr, None)
            if isinstance(extra, dict):
                value = extra.get(key)
                if value is not None:
                    return value
        if hasattr(seg, "get"):
            try:
                value = seg.get(key, default)
            except Exception:
                value = default
            if value is not None:
                return value
        return default

    @staticmethod
    def _seg_type(seg) -> str:
        """取消息段类型（不同版本分别叫 _type / msg_seg_type / type）"""
        for attr in ("_type", "msg_seg_type", "type"):
            value = getattr(seg, attr, None)
            if isinstance(value, str) and value:
                return value
        if isinstance(seg, dict):
            return str(seg.get("type") or "")
        return ""

    @staticmethod
    def _poke_target_id(event) -> str:
        """取出"被戳的人"的 QQ 号，取不到返回空字符串。

        NcatBot 目前只把 notice_type=notify 解析成通用 NotifyEvent，
        这类事件实体上并没有 target_id 属性（target_id 是 PokeNotifyEvent
        才有的），真实字段落在 event.data 里；部分协议端还可能整段缺失。
        因此这里按 实体属性 → 数据模型 → 数据模型 extra 字典 逐层兜底。
        """
        candidates = [getattr(event, "target_id", None)]
        data = getattr(event, "data", None)
        if data is None:
            data = getattr(event, "_data", None)
        if isinstance(data, dict):
            candidates.append(data.get("target_id"))
        elif data is not None:
            candidates.append(getattr(data, "target_id", None))
            extra = getattr(data, "__pydantic_extra__", None)
            if isinstance(extra, dict):
                candidates.append(extra.get("target_id"))
        for value in candidates:
            text = str(value or "").strip()
            if text and text not in ("0", "None"):
                return text
        return ""

    def _bot_self_ids(self) -> set:
        """收集机器人自己的 QQ 号（不同版本的 NcatBot 暴露位置不同）"""
        ids = set()
        for obj in (self, getattr(self, "api", None)):
            if obj is None:
                continue
            val = getattr(obj, "self_id", None)
            if val:
                ids.add(str(val))
            qq = getattr(obj, "qq", None)
            if qq is not None:
                val = getattr(qq, "self_id", None)
                if val:
                    ids.add(str(val))
        return ids

    async def _recover_offline_messages(self):
        """启动时补录 bot 关闭期间的群聊消息到聊天历史

        遍历所有有聊天历史的群，调用 get_group_msg_history 获取最近消息，
        过滤出时间在最后记录时间之后的消息，按时间正序补录。
        图片直接标记[图片]，不调用视觉模型。

        注意：
        - 协议端返回的可能是 dict，也可能是 NapCatModel 对象，统一用 _msg_field 取值
        - last_history_time 记录的是"最后一条消息的服务端时间"，而不是处理时刻，
          否则重启后会把补录窗口整体推到现在，丢消息（原实现的 bug）
        - 协议端不支持 get_group_msg_history 时只告警一次并跳过，不刷屏报错
        """
        bot_ids = self._bot_self_ids()
        total_recovered = 0
        try:
            history_dict = self.data.get("chat_history", {}) or {}
            if not history_dict:
                LOG.info("[离线补录] 无已有聊天历史，跳过补录")
                return
            last_time_dict = self.data.get("last_history_time")
            if not isinstance(last_time_dict, dict):
                last_time_dict = {}
                self.data["last_history_time"] = last_time_dict

            for gid in list(history_dict.keys()):
                gid = str(gid)
                try:
                    last_time = float(last_time_dict.get(gid, 0) or 0)
                    if last_time <= 0:
                        continue  # 没有记录时间，无法判断哪些是离线消息

                    # 取最近 30 条群消息（协议端按倒序返回）
                    result = await self.api.qq.messaging.get_group_msg_history(gid, count=30)
                    messages = self._msg_field(result, "messages", None)
                    if not messages:
                        continue

                    offline_msgs = []
                    newest_ts = last_time
                    seen = set()
                    for msg in messages:
                        msg_time = float(self._msg_field(msg, "time", 0) or 0)
                        if msg_time > newest_ts:
                            newest_ts = msg_time
                        if msg_time <= last_time:
                            continue
                        sender = self._msg_field(msg, "sender", None)
                        sender_id = str(self._msg_field(sender, "user_id", "") or "")
                        if sender_id and sender_id in bot_ids:
                            continue  # 跳过 bot 自己的消息
                        nickname = (str(self._msg_field(sender, "card", "") or "")
                                    or str(self._msg_field(sender, "nickname", "") or "")
                                    or sender_id or "未知")
                        segments = self._msg_field(msg, "message", None) or []
                        if isinstance(segments, str):
                            content = clean_cq_codes(segments)
                        else:
                            content = self._parse_history_msg_text(list(segments))
                            if content in ("", "[非文本消息]"):
                                raw_msg = str(self._msg_field(msg, "raw_message", "") or "")
                                if raw_msg:
                                    content = clean_cq_codes(raw_msg)
                        if not content:
                            continue
                        # 同一条消息（同秒 + 同人 + 同内容）只补录一次
                        key = (sender_id, int(msg_time), content[:60])
                        if key in seen:
                            continue
                        seen.add(key)
                        offline_msgs.append((msg_time, sender_id, nickname, content))

                    if not offline_msgs:
                        # 没有新消息也把水位推进到最新一条，避免下次重复扫描
                        if newest_ts > last_time:
                            last_time_dict[gid] = newest_ts
                        continue

                    # 按时间正序补录，last_history_time 用消息时间而不是处理时刻
                    offline_msgs.sort(key=lambda x: x[0])
                    for msg_time, sender_id, nickname, content in offline_msgs:
                        self._add_to_history(gid, sender_id, nickname, content,
                                             is_bot=False, ts=msg_time)
                    last_time_dict[gid] = newest_ts
                    total_recovered += len(offline_msgs)
                    LOG.info(f"[离线补录] 群 {gid}: 补录 {len(offline_msgs)} 条离线消息")

                except Exception as e:
                    err_text = str(e)
                    if "尚未支持动作" in err_text or "[1404]" in err_text or "1404" in err_text:
                        LOG.warning("[离线补录] 协议端未实现 get_group_msg_history，本次跳过离线补录")
                        break
                    LOG.error(f"[离线补录] 群 {gid} 补录失败: {e}")
                    continue

            if total_recovered > 0:
                self._save_data()
                LOG.info(f"[离线补录] 完成，共补录 {total_recovered} 条离线消息")
            else:
                LOG.info("[离线补录] 无离线消息需要补录")

        except Exception as e:
            LOG.error(f"[离线补录] 整体失败: {e}")

    # ----------------------------------------------------------
    # 历史记录管理
    # ----------------------------------------------------------

    def _get_history(self, group_id: str) -> str:
        return self.data["chat_history"].get(str(group_id), "")

    def _add_to_history(self, group_id: str, user_id: str,
                         user_name: str, content: str, is_bot: bool = False,
                         ts: float = None):
        """追加一条聊天历史

        Args:
            ts: 这条消息的时间戳。补录离线消息时传服务端消息时间，
                普通聊天不传（用当前时间）。last_history_time 用它推进水位。
        """
        gid = str(group_id)
        if gid not in self.data["chat_history"]:
            self.data["chat_history"][gid] = ""
        prefix = "喵喵" if is_bot else user_name
        self.data["chat_history"][gid] += f"\n{prefix}：{content}"
        # 记录最后一条已记录消息的时间戳（用于启动时补录离线消息）
        if "last_history_time" not in self.data:
            self.data["last_history_time"] = {}
        prev = float(self.data["last_history_time"].get(gid, 0) or 0)
        self.data["last_history_time"][gid] = max(prev, float(ts)) if ts else time.time()
        # 前缀缓存友好：平时只往后追加，不动前面；涨到 history_trim_at 字才裁一次，
        # 裁完只留最后 history_keep_chars 字（裁的时候从整行边界切，别把半句留成开头）
        try:
            trim_at = max(2000, int(self.get_config("history_trim_at") or 15000))
            keep = max(300, int(self.get_config("history_keep_chars") or 3000))
        except Exception:
            trim_at, keep = 15000, 3000
        text = self.data["chat_history"][gid]
        if len(text) > trim_at:
            cut = text[-keep:]
            nl = cut.find("\n")
            if 0 < nl < 200:
                cut = cut[nl + 1:]
            self.data["chat_history"][gid] = cut.lstrip("\n")
            LOG.info("[历史] 群 %s 记录超 %d 字，裁剪到 %d 字", gid, trim_at, len(self.data["chat_history"][gid]))

    def _clear_history(self, group_id: str):
        self.data["chat_history"][str(group_id)] = ""

    # ----------------------------------------------------------
    # 引用消息处理（修复版）
    # ----------------------------------------------------------

    async def _replace_at_with_nickname(self, raw: str, event) -> str:
        """将 raw 中的 [CQ:at,qq=123456] 替换为 @群昵称，让大模型更容易理解

        优先使用群名片(card)，其次用昵称(nickname)，获取失败则用QQ号兜底
        """
        at_uids = []
        for seg in event.message:
            seg_type = self._seg_type(seg)
            if seg_type == 'at':
                at_uid = getattr(seg, 'user_id', None) or getattr(seg, 'qq', None)
                if at_uid:
                    at_uids.append(str(at_uid))

        if not at_uids:
            return raw

        for uid in at_uids:
            nickname = uid  # 兜底用QQ号
            try:
                member_info = await self.api.qq.query.get_group_member_info(
                    event.group_id, int(uid)
                )
                # 兼容字典和对象两种返回格式
                if isinstance(member_info, dict):
                    card = member_info.get('card', '')
                    nick = member_info.get('nickname', '')
                else:
                    card = getattr(member_info, 'card', '')
                    nick = getattr(member_info, 'nickname', '')
                if card:
                    nickname = card
                elif nick:
                    nickname = nick
            except Exception:
                pass  # 获取失败，用QQ号兜底

            # 在 raw 中替换 [CQ:at,qq=123456] 为 @昵称
            raw = re.sub(rf'\[CQ:at,qq={uid}[^\]]*\]', f'@{nickname}', raw)

        return raw

    # ---- 引用消息：本地缓存优先（OpenQQ 未实现 get_msg）----

    @staticmethod
    def _chat_key(event) -> str:
        """会话标识：群聊 g<群号>，私聊 p<QQ号>"""
        gid = getattr(event, "group_id", None)
        if gid:
            return "g" + str(gid)
        return "p" + str(getattr(event, "user_id", "") or "")

    def _remember_message(self, event) -> None:
        """把收到的消息记进本地缓存，供引用回复时按 message_id 还原内容"""
        try:
            mid = getattr(event, "message_id", None)
            if mid is None:
                return
            message_array = getattr(event, "message", None)
            segments = message_array.to_list() if message_array is not None else []
            now = time.time()
            key = str(mid)
            self._msg_cache[key] = {
                "message": segments,
                "raw_message": getattr(event, "raw_message", "") or "",
                "user_id": str(getattr(event, "user_id", "") or ""),
                "chat": self._chat_key(event),
                "time": now,
            }
            self._msg_cache.move_to_end(key)
            # 淘汰过旧 / 超量的条目
            while self._msg_cache:
                if (
                    len(self._msg_cache) <= self._msg_cache_max
                    and (now - next(iter(self._msg_cache.values()))["time"]) <= self._msg_cache_ttl
                ):
                    break
                self._msg_cache.popitem(last=False)
        except Exception as e:  # 缓存失败绝不影响正常聊天
            LOG.debug("缓存消息失败: %s", e)

    @staticmethod
    def _extract_quoted_parts(segments, raw_message: str = ""):
        """从消息段列表（dict 或段对象）里提取文本 / 图片信息"""
        raw_text = ""
        image_url = None
        image_file = None
        image_path = None
        for seg in segments or []:
            if isinstance(seg, dict):
                seg_type = seg.get("type", "")
                seg_data = seg.get("data") or {}
            else:
                seg_type = getattr(seg, "_type", "") or getattr(seg, "type", "")
                seg_data = seg.model_dump(exclude_none=True) if hasattr(seg, "model_dump") else {}
            if seg_type in ("text", "plaintext"):
                raw_text += seg_data.get("text", "")
            elif seg_type == "image":
                if not image_file:
                    image_url = seg_data.get("url", "")
                    image_file = seg_data.get("file", "")
                    image_path = seg_data.get("path", "")
            elif seg_type in ("json", "xml", "share"):
                # 被引用的也可能是个链接卡片：把里面的 URL 抠出来当文本
                try:
                    _blob = json.dumps(seg_data, ensure_ascii=False)
                except Exception:
                    _blob = str(seg_data)
                for _u in extract_links(_blob):
                    if _u not in raw_text:
                        raw_text += f" {_u}"

        if not raw_text and raw_message:
            raw_text = raw_message

        text_only = clean_cq_codes(raw_text) if raw_text else ""
        if image_file and not text_only:
            text_only = "[图片]"
        return (
            (text_only if text_only else "[非文本消息]"),
            (image_url or None),
            (image_file or None),
            (image_path or None),
        )

    async def _get_quoted_message(self, event):
        """获取引用消息的文本和图片信息

        返回 (text, image_url, image_file, image_path)。
        OpenQQ 没有实现 get_msg，引用段里的 id 由协议端决定：打过补丁之后它就是
        被引用消息真实的 message_id，因此只按 id 精确查「收到的缓存」和「自己发出
        的记录」，两处都没有就放弃 —— 绝不按偏移量猜，猜错比读不到更糟。
        """
        reply_segments = event.message.filter(Reply)
        if not reply_segments:
            return None, None, None, None

        reply_id = reply_segments[0].id
        if not reply_id:
            return None, None, None, None

        LOG.info("引用消息 ID: %s", reply_id)

        # 1. 本地缓存精确命中
        cached = self._msg_cache.get(str(reply_id))
        if cached:
            self._msg_cache.move_to_end(str(reply_id))
            text_result, image_url, image_file, image_path = self._extract_quoted_parts(
                cached.get("message"), cached.get("raw_message", "")
            )
            LOG.info("引用消息解析(本地缓存): text=%s, image_file=%s",
                     text_result[:50] if text_result else "None",
                     image_file or "None")
            return text_result, image_url, image_file, image_path

        # 2. 自己发出的消息（出站记录）—— id 相同才算命中
        item = msg_registry.get(str(reply_id))
        if item:
            text_result, image_url, image_file, image_path = self._extract_quoted_parts(
                item.get("message"), item.get("raw_message", "")
            )
            LOG.info("引用消息解析(出站记录): text=%s, image_file=%s",
                     text_result[:50] if text_result else "None",
                     image_file or "None")
            return text_result, image_url, image_file, image_path

        # 3. 再回退到 get_msg（NapCat 等完整实现支持）
        try:
            reply_msg = await self.api.qq.query.get_msg(message_id=reply_id)
            if not reply_msg:
                LOG.warning("get_msg 返回空")
                return None, None, None, None

            text_result, image_url, image_file, image_path = self._extract_quoted_parts(
                getattr(reply_msg, "message", None),
                getattr(reply_msg, "raw_message", "") or "",
            )
            LOG.info("引用消息解析(get_msg): text=%s, image_file=%s",
                     text_result[:50] if text_result else "None",
                     image_file or "None")
            return text_result, image_url, image_file, image_path

        except APINotFoundError:
            LOG.info("引用消息 %s 无法还原（本地缓存未命中且协议端不支持 get_msg），跳过引用内容", reply_id)
            return None, None, None, None
        except Exception as e:
            LOG.error("获取引用消息失败: %s", e)
            traceback.print_exc()
            return None, None, None, None

    # ----------------------------------------------------------
    # 发送图片
    # ----------------------------------------------------------

    async def _try_code_run(self, event, plain_text: str, uid: str, is_group: bool = True) -> bool:
        """尝试处理代码运行功能，返回 True 表示已处理，无需继续

        流程：
        1. 检查用户是否在等待输入状态 → 处理回复并运行代码
        2. 检查是否是"代码运行:"触发 → 保存代码并询问输入
        """
        if not self.code_runner:
            return False

        # 1. 检查用户是否在等待输入
        if self.code_runner.is_waiting_input(uid):
            result = await self.code_runner.handle_user_reply(uid, plain_text)
            message = [{"type": "text", "data": {"text": result}}]
            if is_group:
                await self.api.qq.messaging.send_group_msg(str(event.group_id), message)
            else:
                await self.api.qq.messaging.send_private_msg(str(event.user_id), message)
            return True

        # 2. 检查是否是代码运行触发（支持中英文冒号）
        code_trigger = None
        if plain_text.startswith('代码运行:'):
            code_trigger = '代码运行:'
        elif plain_text.startswith('代码运行：'):
            code_trigger = '代码运行：'

        if code_trigger:
            code = plain_text[len(code_trigger):].strip()
            self.code_runner.start_session(uid, code)
            msg = "请输入输入内容喵~"
            message = [{"type": "text", "data": {"text": msg}}]
            if is_group:
                await self.api.qq.messaging.send_group_msg(str(event.group_id), message)
            else:
                await self.api.qq.messaging.send_private_msg(str(event.user_id), message)
            return True

        return False

    async def _send_image(self, event, image_url: str, retries: int = 3):
        """发送图片到群聊（使用 OneBot11 原始消息格式），失败自动重试"""
        last_err = None
        for attempt in range(retries):
            try:
                message = [{"type": "image", "data": {"file": image_url}}]
                await self.api.qq.messaging.send_group_msg(event.group_id, message)
                return True
            except Exception as e:
                last_err = e
                LOG.error("发送图片失败(第%d次): %s", attempt + 1, e)
                if attempt < retries - 1:
                    await asyncio.sleep(2.0 * (attempt + 1))  # 递增等待：2s、4s
        try:
            await event.reply(text=f"发送图片失败了喵~ ")
        except Exception:
            pass
        return False

    # ----------------------------------------------------------
    # 图生图（引用图片 → 按用户要求改图）
    # ----------------------------------------------------------

    # 改图粗筛：命中这些词才去问小模型（判定要多花一次调用，别每条引用图都问）
    _IMAGE_EDIT_HINTS = (
        "改", "换", "变", "修", "润色", "调色", "加", "去", "删", "抠", "扣",
        "生成", "做成", "弄成", "画成", "重绘", "美化", "放大", "超分",
        "水彩", "油画", "素描", "线稿", "像素", "动漫风", "二次元", "赛博", "国风", "古风",
        "表情包", "头像", "壁纸", "背景", "穿", "戴",
    )

    @classmethod
    def _looks_like_image_edit(cls, text: str) -> bool:
        """粗筛：这句话像不像"要对这张图动手"（真正的判定交给小模型）"""
        t = (text or "").strip()
        if not t:
            return False
        return any(h in t for h in cls._IMAGE_EDIT_HINTS)

    async def _send_raw_image(self, event, file: str, is_group: bool = True,
                              as_sticker: bool = False) -> bool:
        """发一张图（URL / base64:// / 本地路径都行），群聊私聊通用

        不复用 _send_image：那个失败时会自己回一句「发送图片失败了喵~」，
        改图流程自己有兜底话术，别让用户一次收到两条道歉。

        as_sticker=True 时带 sub_type=1，QQ 会把图当表情包渲染（缩略小图、点开才看大图），
        表情包工具必须走这条路，否则会糊一大张图占满聊天窗口。
        """
        if not file:
            return False
        seg_data: Dict[str, Any] = {"file": file}
        if as_sticker:
            seg_data["sub_type"] = 1
            seg_data["summary"] = "[动画表情]"
        message = [{"type": "image", "data": seg_data}]
        try:
            if is_group:
                await self.api.qq.messaging.send_group_msg(str(event.group_id), message)
            else:
                await self.api.qq.messaging.send_private_msg(str(event.user_id), message)
            return True
        except Exception as e:
            LOG.warning("[改图] 发图失败（%s）: %s", str(file)[:60], e)
            return False

    async def _send_generated_image(self, event, url: str = "", b64: str = "",
                                    is_group: bool = True) -> bool:
        """把生成的图发出去：URL 直发 → 落盘发本地路径（meme_maker 同款）→ base64"""
        if url and await self._send_raw_image(event, url, is_group=is_group):
            return True
        # URL 发不出去（QQ 那头拉不到图床）→ 自己下下来，换别的发法
        data_b64 = b64 or ""
        data = None
        if not data_b64 and url:
            try:
                resp = await asyncio.to_thread(requests.get, url, timeout=30)
                resp.raise_for_status()
                data = resp.content
                data_b64 = base64.b64encode(data).decode("ascii")
            except Exception as e:
                LOG.warning("[改图] 下载生成图失败: %s", e)
        elif data_b64:
            try:
                data = base64.b64decode(data_b64)
            except Exception:
                data = None
        if data:
            # 落盘再发：本机和 QQ 在同一台机器上，本地路径这条路实测最稳（meme_maker 就这么发）
            try:
                d = os.path.join(tempfile.gettempdir(), "darling_image_edit")
                os.makedirs(d, exist_ok=True)
                fp = os.path.join(d, f"edit_{int(time.time() * 1000)}.jpg")
                with open(fp, "wb") as f:
                    f.write(data)
                if await self._send_raw_image(event, fp, is_group=is_group):
                    LOG.info("[改图] 改用本地文件发图: %s", fp)
                    return True
            except Exception as e:
                LOG.warning("[改图] 落盘发图失败: %s", e)
        if data_b64:
            LOG.info("[改图] 改用 base64 发图（约 %d KB）", len(data_b64) // 1024)
            return await self._send_raw_image(event, f"base64://{data_b64}", is_group=is_group)
        return False

    # ----------------------------------------------------------
    # 表情包
    # ----------------------------------------------------------

    # 「惊讶1」「惊讶2」这类带尾部数字的文件算同一组，统一用基名「惊讶」引用
    _MEME_INDEX_SUFFIX_RE = re.compile(r"^(.*\D)(\d{1,2})$")

    # 模型按提示词输出 [表情包:兴奋] / 【表情包：生气】 都认，取到名字就去发图
    _MEME_MARK_RE = re.compile(
        r"[\[【]\s*(?:表情包|表情|meme)\s*[:：]\s*([^\]】\n]{1,20}?)\s*[\]】]",
        re.IGNORECASE,
    )

    def _meme_dir(self) -> str:
        """表情包目录：配置优先，留空用插件自带的 meme/"""
        d = str(self.get_config("meme_dir") or "").strip()
        if not d:
            d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "meme")
        return d

    def _meme_index_map(self) -> Dict[str, str]:
        """文件名（不含扩展名）-> 绝对路径。目录小，每次现扫，避免缓存过期"""
        d = self._meme_dir()
        try:
            files = os.listdir(d)
        except Exception as e:
            LOG.warning("[表情包] 读不了目录 %s: %s", d, e)
            return {}
        idx: Dict[str, str] = {}
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                continue
            stem = stem.strip()
            if stem:
                idx[stem] = os.path.join(d, f)
        return idx

    def _meme_groups(self) -> Dict[str, List[str]]:
        """基名 -> [绝对路径...]。带尾部数字的文件算同一组（惊讶1/惊讶2 → 惊讶），
        模型只说「惊讶」时随机挑一张发"""
        groups: Dict[str, List[str]] = {}
        for stem, path in self._meme_index_map().items():
            m = self._MEME_INDEX_SUFFIX_RE.match(stem)
            base = (m.group(1).strip() if m else stem) or stem
            groups.setdefault(base, []).append(path)
        for v in groups.values():
            v.sort()
        return groups

    def _meme_hint(self) -> str:
        """喂给模型的"你可以发表情包"提示（文件名即含义，多张同名只报基名）"""
        if not bool(self.get_config("meme_enabled", True)):
            return ""
        groups = self._meme_groups()
        names = sorted(groups.keys())
        if not names:
            return ""
        return (
            "【表情包】回复最后可单独一行写 [表情包:名字] 发图，名字从这些里选："
            + " / ".join(names) + "。\n"
            "带入情绪或态度时（笑、开心、得意、无语、吐槽、生气、委屈、撒娇、"
            "震惊、疑惑、困、害羞、夸人、被夸、被逗…）顺手配一张最贴的，别太保守，一次最多一张。\n"
            "整条只写这一行就等于只发一张图；对方在问问题、要信息、要你做事时，用文字回答。"
        )

    @classmethod
    def _extract_meme_mark(cls, text: str):
        """把回复里的 [表情包:名字] 抠出来，返回 (正文, 名字)；没有就是 (原文, "")"""
        t = text or ""
        m = cls._MEME_MARK_RE.search(t)
        if not m:
            return t, ""
        name = (m.group(1) or "").strip()
        t = cls._MEME_MARK_RE.sub("", t)
        t = re.sub(r"[ \t]+\n", "\n", t)
        t = re.sub(r"\n{2,}", "\n", t).strip()
        return t, name

    _QUESTION_RE = re.compile(
        r"[？?]|吗|呢|多少|怎么|为什么|为何|哪[个里儿]|谁|几点|几号|帮我|能不能|可不可以|是不是|有没有")

    @classmethod
    def _looks_like_question(cls, text: str) -> bool:
        """问句/求助：这种消息不允许用「只发一个表情包」糊弄过去"""
        return bool(cls._QUESTION_RE.search(text or ""))

    @classmethod
    def _is_meow_noise(cls, text: str) -> bool:
        """只有「喵~」这类收尾语气、没有实际内容 → 视为没说话（可以只发表情包）"""
        t = (text or "").strip()
        if not t:
            return True
        return re.sub(r"[喵~\s～!！。.，,、？?…··]", "", t) == ""

    def _take_meme_name(self, text: str):
        """先按 [表情包:名字] 抠；模型偷懒只写了个 [兴奋] 时，用已知表情名兜底。
        抠完只剩「喵~」这种语气词的，当作没有正文（纯表情包回复）。"""
        body, name = self._extract_meme_mark(text)
        if not name:
            t = body or ""
            m = re.search(r"[\[【]\s*([^\]】\n]{1,20}?)\s*[\]】]\s*$", t)
            if not m:
                return body, ""
            cand = (m.group(1) or "").strip()
            if cand in self._meme_index_map() or cand in self._meme_groups():
                body, name = t[: m.start()].rstrip(), cand
            else:
                return body, ""
        if name and self._is_meow_noise(body):
            body = ""
        return body, name

    def _meme_rate_ok(self, chat_key: str) -> bool:
        """频控：同一会话 1 分钟 1 张、10 分钟 5 张（默认值，可在配置里改）"""
        try:
            per_min = int(self.get_config("meme_max_per_minute", 1))
        except Exception:
            per_min = 1
        try:
            per_10min = int(self.get_config("meme_max_per_10min", 5))
        except Exception:
            per_10min = 5
        now = time.time()
        key = str(chat_key)
        bucket = [t for t in (self._meme_sent.get(key) or []) if now - t < 600.0]
        self._meme_sent[key] = bucket
        if per_min > 0 and bucket and (now - bucket[-1]) < (60.0 / per_min):
            return False
        if per_10min > 0 and len(bucket) >= per_10min:
            return False
        return True

    async def _send_meme(self, event, name: str, chat_key: str,
                         is_group: bool = True) -> bool:
        """按名字发一张表情包（本地路径 → base64 兜底），频控在真正发之前判"""
        if not bool(self.get_config("meme_enabled", True)):
            return False
        name = (name or "").strip().strip("[]【】").strip()
        if not name:
            return False
        idx = self._meme_index_map()
        groups = self._meme_groups()
        path = idx.get(name)
        if path:
            # 模型直接写了「惊讶1」这种具体文件名，就发那一张
            pass
        elif name in groups:
            # 「惊讶」有多张（惊讶1/惊讶2）→ 随机挑一张
            path = random.choice(groups[name])
            LOG.info("[表情包] %s 有 %d 张，随手发一张：%s", name, len(groups[name]),
                     os.path.basename(path))
        else:
            # 模型可能写成"兴奋的猫猫""生气的表情"——先按基名模糊匹配，再按文件名
            for k, v in groups.items():
                if k and (k in name or name in k):
                    path, name = random.choice(v), k
                    LOG.info("[表情包] 模糊匹配到「%s」，共 %d 张", k, len(v))
                    break
            if not path:
                for k, v in idx.items():
                    if k and (k in name or name in k):
                        path, name = v, k
                        break
        if not path:
            LOG.info("[表情包] 没有这张（%s），跳过", name[:20])
            return False
        if not self._meme_rate_ok(chat_key):
            LOG.info("[表情包] 频控拦下（%s %s）：%s", "群" if is_group else "私聊",
                     chat_key, name)
            return False
        ok = await self._send_raw_image(event, path, is_group=is_group, as_sticker=True)
        if not ok:
            # 本地路径发不出去就去 base64 再试一次（和改图同款兜底）
            try:
                with open(path, "rb") as f:
                    data = f.read()
                ok = await self._send_raw_image(
                    event, "base64://" + base64.b64encode(data).decode("ascii"),
                    is_group=is_group, as_sticker=True)
            except Exception as e:
                LOG.warning("[表情包] 读文件失败 %s: %s", path, e)
        if ok:
            self._meme_sent.setdefault(str(chat_key), []).append(time.time())
            # 只发一个表情包也算"说过话"：更新群冷却，免得下一条消息立刻又被回
            if is_group:
                try:
                    self._bot_last_reply[str(event.group_id)] = time.time()
                except Exception:
                    pass
            LOG.info("[表情包] 已发出 %s → %s", name, chat_key)
        return ok

    async def _text_answer_for_question(self, question: str, base_url: str, api_key: str,
                                       history_text: str = "") -> str:
        """纯表情包回复撞上问句时的补救：再要一句正经文字（模型偶尔不听话）"""
        try:
            _txt = await _ai(
                darling_chat_text,
                prompt=f"对方刚问你：{question}\n用一两句话正经回答，别发表情包，也别回 SKIP。",
                base_url=base_url,
                api_key=api_key,
                history_text=history_text,
                enable_web_search=False,
                max_output_tokens=200,
                timeout=45.0,
            )
            _txt = (extract_after_think_tag(_txt or "", question) or "").strip()
            if not _txt or _txt.upper().startswith("SKIP"):
                return ""
            return _txt
        except Exception as e:
            LOG.warning("[表情包] 补文字失败: %s", e)
            return ""

    async def _try_image_edit(self, event, gid, user_id: str, sender_name: str,
                              instruction: str, image_url: str = "",
                              image_path: Optional[str] = None,
                              image_urls: Optional[List[str]] = None,
                              image_paths: Optional[List[str]] = None,
                              history_text: str = "", is_group: bool = True) -> bool:
        """引用了/发了图 + 想改图 → 图生图（seedream，关水印）

        image_urls / image_paths: 多张参考图（用户在一条消息里连发几张时用）；
            只给单张时会退回 image_url / image_path。

        Returns:
            True  - 已经处理并回复过了，调用方应当直接 return
            False - 不是改图需求（或配置关闭 / 生成失败到没法回），继续走正常看图流程
        """
        if not bool(self.get_config("image_edit_enabled", True)):
            return False
        text = (instruction or "").strip()
        if not text or not self._looks_like_image_edit(text):
            return False
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        if not base_url or not api_key:
            return False

        # 1) 意图判定：粗筛命中 → 小模型定「改图 or 只是看看」（判定类永远关思考，用最便宜的模型）
        judge_model = str(self.get_config("image_edit_judge_model") or "").strip() or DEFAULT_SIMPLE_MODEL
        try:
            intent = await _ai(ai_judge_image_edit, text, base_url, api_key,
                               model_id=judge_model)
        except Exception as e:
            LOG.error("[改图] 意图判定异常: %s", e)
            return False
        if intent != "edit":
            return False

        model_id = str(self.get_config("image_edit_model") or "").strip() or DEFAULT_IMAGE_EDIT_MODEL
        size = str(self.get_config("image_edit_size") or "1K").strip() or "1K"
        watermark = bool(self.get_config("image_edit_watermark", False))
        try:
            timeout = float(self.get_config("image_edit_timeout", 180) or 180)
        except Exception:
            timeout = 180.0
        LOG.info("[改图] %s 判定要改图 → %s / %s / 水印=%s | %s",
                 gid, model_id, size, watermark, text[:60])
        t0 = time.time()

        # 送几张参考图：优先用多图列表（urls / paths 按位对齐，不能过滤空位，
        # 否则"第一张只有 url、第二张只有本地路径"会串位）；只有单张时走老参数
        ref_urls = list(image_urls or [])
        ref_paths = list(image_paths or [])
        if not any(ref_urls) and not any(ref_paths):
            ref_urls = [image_url or ""]
            ref_paths = [image_path or ""]
        try:
            max_refs = int(self.get_config("image_edit_max_refs", 4) or 4)
        except Exception:
            max_refs = 4
        max_refs = max(1, min(10, max_refs))
        ref_urls, ref_paths = ref_urls[:max_refs], ref_paths[:max_refs]

        # 2) 图生图（同步 HTTP，扔线程池，别卡住事件循环）
        #    走火山方舟（seedream 只在方舟），所以 base_url / key 用 ark_* 那一套
        ark_base = str(self.get_config("ark_base_url") or DEFAULT_ARK_BASE_URL).strip() or DEFAULT_ARK_BASE_URL
        ark_key = str(self.get_config("ark_api_key") or "").strip()
        if not ark_key:
            LOG.warning("[改图] 没有配置 ark_api_key，图生图跳过")
            return False
        try:
            res = await _ai(generate_image_edit,
                            prompt=text,
                            base_url=ark_base,
                            api_key=ark_key,
                            image_url=image_url or "",
                            image_path=image_path or "",
                            image_urls=ref_urls,
                            image_paths=ref_paths,
                            model_id=model_id,
                            size=size,
                            watermark=watermark,
                            timeout=timeout)
        except Exception as e:
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        if not res.get("ok"):
            LOG.warning("[改图] 生成失败（%.1fs）: %s", time.time() - t0, res.get("error"))
            try:
                await event.reply(text="喵呜，这张图改失败了喵~ 等下再让喵喵试试")
            except Exception:
                pass
            return True
        LOG.info("[改图] 生成成功（%.1fs，参考图 %d 张）",
                 time.time() - t0, int(res.get("refs") or 0))

        # 3) 先把图发出去
        if not await self._send_generated_image(
                event, url=res.get("url") or "", b64=res.get("b64") or "",
                is_group=is_group):
            try:
                await event.reply(text="图改好了，可是喵喵发不出去喵~")
            except Exception:
                pass
            return True

        # 4) 让 LLM 就「改好了」回一句话（不念画面、不解释过程）
        who = (sender_name or "").strip() or ("群友" if is_group else "主人")
        n_refs = int(res.get("refs") or 0)
        ref_note = f"（{who}一次发了 {n_refs} 张图，" if n_refs > 1 else f"（{who}发了这张图，"
        reply_prompt = (
            f"{ref_note}要求你：{text}）\n"
            "图已经按他的要求改好并发给他了。用一两句话回应他：说改好了，"
            "可以问问要不要再调整（换风格、加细节之类）。"
            "不要复述画面，不要用括号写旁白，不要解释你是怎么改的。"
        )
        try:
            ans = await _ai(darling_chat_text, reply_prompt, base_url, api_key,
                            history_text=history_text or "",
                            enable_web_search=False)
        except Exception as e:
            LOG.error("[改图] 回应生成失败: %s", e)
            ans = ""
        ans = extract_after_think_tag(str(ans or ""), text).strip()
        if not ans:
            ans = "改好啦喵~ 看看这样行不行，不满意再跟喵喵说"
        ans = ensure_meow_tail(ans)

        # 5) 发文字（群聊保留 @ 解析），再补一条机器人历史（用户那条早就记过了）
        try:
            if is_group:
                clean_text, at_qqs = self._parse_at_mentions(ans, gid)
                await self._send_text_messages(event, clean_text, is_group=True,
                                               at_user_ids=at_qqs)
            else:
                await self._send_text_messages(event, ans, is_group=False)
        except Exception as e:
            LOG.error("[改图] 发文字失败: %s", e)
        # 私聊没有历史表（_get_history 只服务群聊），别往没人读的桶里写
        if is_group:
            try:
                self._add_to_history(gid, "", "喵喵", ans, is_bot=True)
            except Exception as e:
                LOG.warning("[改图] 写历史失败: %s", e)
        # 用户刚跟喵喵交互过：续上活跃窗口和冷却，别让下一句话当陌生人处理
        if is_group:
            try:
                uid_s = str(user_id)
                self.active_sessions[(gid, uid_s)] = time.time() + 30
                self.last_chat_time[uid_s] = time.time()
            except Exception:
                pass
        return True

    async def _send_text_messages(self, event, full_text: str, is_group: bool = True,
                                    at_user_ids: List[str] = None,
                                    progress: bool = True):
        """将文本按喵~分割成多条消息，逐条发送

        特点：
        - 不带引用，纯文本发送（at_user_ids 指定的群友以真正的@段发送）
        - 每条消息之间有随机间隔（0.8~2.0秒），模拟人类打字
        - 连续的~（如喵~~）不会被拆成多条
        - 分割时包含后续常规标点符号（! ? 。等），避免下条以标点开头
        - progress=False 表示这是困难任务的"正在想"播报，不要停掉播报任务
        """
        if progress:
            self._stop_hard_progress(self._session_key(event, is_group))
        full_text = strip_bot_prefix(full_text)
        sentences = split_into_sentences(full_text)
        if not sentences:
            return

        for i, sentence in enumerate(sentences):
            if i > 0:
                await asyncio.sleep(random.uniform(0.8, 2.0))

            message = []
            # 第一条消息前插入真正的@消息段（QQ at 通过消息段实现，不只是文本）
            if i == 0 and at_user_ids:
                for qq in at_user_ids:
                    message.append({"type": "at", "data": {"qq": str(qq)}})
                # QQ 里手动 @ 之后会跟一个空格，补上避免「@昵称正文」粘在一起
                message.append({"type": "text", "data": {"text": " "}})
            message.append({"type": "text", "data": {"text": sentence}})
            try:
                if is_group:
                    await self.api.qq.messaging.send_group_msg(str(event.group_id), message)
                    self._bot_last_reply[str(event.group_id)] = time.time()
                    self._note_bot_speech(event.group_id)
                else:
                    await self.api.qq.messaging.send_private_msg(str(event.user_id), message)
            except Exception as e:
                LOG.error("逐条发送消息失败（第%d条）: %s", i + 1, e)

    async def _get_group_member_map(self, group_id) -> dict:
        """获取群成员映射 {QQ号: 昵称}，带10分钟缓存"""
        gid = str(group_id)
        now = time.time()
        cache = self._group_members_cache.get(gid)
        if cache and now - cache.get("time", 0) < 600:
            return cache["members"]
        members = {}
        try:
            result = await self.api.qq.query.get_group_member_list(gid)
            for m in result:
                qq = str(m.get("user_id", ""))
                if not qq:
                    continue
                name = m.get("card", "") or m.get("nickname", "") or qq
                members[qq] = name
        except Exception as e:
            LOG.error("获取群成员列表失败: %s", e)
            return members
        self._group_members_cache[gid] = {"time": now, "members": members}
        return members

    async def _group_name(self, group_id) -> str:
        """当前群名（带缓存；取不到就返回空串，由调用方兜底）"""
        gid = str(group_id)
        cache = getattr(self, "_group_name_cache", None)
        if not isinstance(cache, dict):
            self._group_name_cache = cache = {}
        if gid in cache:
            return cache[gid]
        name = ""
        try:
            info = await self.api.qq.query.get_group_info(gid)
            name = str(
                getattr(info, "group_name", "")
                or getattr(info, "name", "")
                or (info.get("group_name", "") if hasattr(info, "get") else "")
                or ""
            )
        except Exception as e:
            LOG.debug("[群名] 取群 %s 的名字失败：%s", gid, e)
        cache[gid] = name
        return name

    async def _get_group_members_desc(self, group_id, limit: int = 50) -> str:
        """获取群成员描述字符串 'QQ号(昵称)' 列表，供 AI 选择@谁"""
        members = await self._get_group_member_map(group_id)
        if not members:
            return ""
        lines = []
        for qq, name in list(members.items())[:limit]:
            lines.append(f"{qq}({name})")
        desc = "\n".join(lines)
        if len(members) > limit:
            desc += f"\n（群成员较多，仅展示前{limit}个，只能@列表中出现的人）"
        return desc

    def _parse_at_mentions(self, text: str, group_id) -> tuple:
        """解析 AI 回复中的 @QQ号/@昵称 标记，返回 (清洗后文本, [QQ号列表])

        把文本标记转换为真正的 at 消息段需要 QQ 号，昵称通过群成员映射反查。
        """
        gid = str(group_id)
        cache = self._group_members_cache.get(gid, {})
        qq_to_name = cache.get("members", {})
        name_to_qq = {}
        for qq, name in qq_to_name.items():
            if name and name not in name_to_qq:
                name_to_qq[name] = qq
        at_ids = []

        # 1. 解析 @QQ号（5位以上数字）
        def replace_qq(m):
            qq = m.group(1)
            if qq in qq_to_name:
                at_ids.append(qq)
                return ''
            return m.group(0)
        text = re.sub(r'@(\d{5,})', replace_qq, text)

        # 2. 解析 @昵称（按长度从长到短匹配，避免部分匹配）
        sorted_names = sorted(name_to_qq.keys(), key=len, reverse=True)
        for name in sorted_names:
            pattern = r'@' + re.escape(name) + r'(?![\w\u4e00-\u9fa5])'
            def repl(m, qq=name_to_qq[name]):
                if qq not in at_ids:
                    at_ids.append(qq)
                return ''
            text = re.sub(pattern, repl, text)

        # 去重保序
        seen = set()
        at_ids = [x for x in at_ids if not (x in seen or seen.add(x))]
        return text.strip(), at_ids

    async def _get_image_local_path(self, image_file: str) -> Optional[str]:
        """把图片标识解析成本地可读路径

        OpenQQ 既没有 get_image 也不给图片 url，只能按文件名去 QQ 的本地图片
        目录里找（os.walk 放到线程里执行，避免卡住事件循环导致心跳超时）。
        """
        if not image_file:
            return None

        # 1) 本地目录按文件名命中（OpenQQ 场景的主要路径）
        try:
            local = await asyncio.to_thread(_resolve_local_image, image_file)
        except Exception as e:
            LOG.error("[图片兜底] 本地目录查找失败: %s", e)
            local = None
        if local:
            LOG.info("[图片兜底] 本地目录命中: %s", local)
            return local

        # 2) 回退到协议端的 get_image（NapCat 等完整实现支持）
        try:
            raw_api = getattr(self.api.qq, '_api', None)
            if raw_api is None:
                return None
            data = await raw_api._call_data("get_image", {"file": image_file})
            if isinstance(data, dict):
                local_path = data.get("file")
            else:
                local_path = getattr(data, 'file', None)
            if local_path:
                LOG.info("[图片兜底] get_image成功: %s", local_path)
            return local_path
        except Exception as e:
            LOG.error("[图片兜底] get_image失败: %s", e)
            return None

    async def _describe_image(self, image_url: str, image_file: str = None) -> str:
        """调用视觉模型生成图片描述，用于存入历史记录

        优先使用本地缓存路径（get_image 获取），避免QQ图片URL下载400失败。
        """
        try:
            base_url = str(self.get_config("deepseek_base_url") or "")
            api_key = str(self.get_config("deepseek_api_key") or "")
            if not base_url or not api_key or (not image_url and not image_file):
                return "[图片]"

            visual_cat = VisualDarlingChat(base_url=base_url, api_key=api_key)

            # 1) 尝试用 get_image 拿本地缓存路径（最可靠，QQ图片URL经常400）
            local_path = await self._get_image_local_path(image_file)

            desc = await _ai(visual_cat.chat_with_image,
                image_url=image_url or "",
                image_path=local_path,
                user_prompt="请用一句话简洁描述这张图片的内容，不要加喵~，不要加动作描述，直接说图片内容",
                history_text="",
                enable_web_search=False,  # 图片描述不需要联网，节省成本
                max_side=512  # 存历史的一句话描述用低分辨率，大幅降低token消耗
            )
            # 识别失败时降级为[图片]，不把错误提示存入历史
            if not desc or "打不开" in desc or "卡壳" in desc:
                return "[图片]"
            # 清理可能的喵~后缀和动作描述
            desc = desc.replace("喵~", "").strip()
            desc = re.sub(r'^（[^）]*）', '', desc).strip()
            return f"[图片:{desc}]" if desc else "[图片]"
        except Exception as e:
            LOG.error("图片描述生成失败: %s", e)
            return "[图片]"

    async def _describe_audio(self, audio_url: str) -> str:
        """调用多模态模型转写语音内容，用于存入历史记录"""
        try:
            base_url = str(self.get_config("deepseek_base_url") or "")
            api_key = str(self.get_config("deepseek_api_key") or "")
            if not base_url or not api_key or not audio_url:
                return "[语音]"

            visual_cat = VisualDarlingChat(base_url=base_url, api_key=api_key)
            desc = await _ai(visual_cat.describe_audio, audio_url)
            return desc if desc and desc != "[语音]" else "[语音]"
        except Exception as e:
            LOG.error("语音描述生成失败: %s", e)
            return "[语音]"

    async def _get_forward_content(self, forward_seg) -> str:
        """获取合并转发消息的内容摘要

        NapCat 上报的 forward 段 id 是 resid（字符串），而 ncatbot 框架
        get_forward_msg 强制 int(message_id) 导致查询失败。
        这里直接调用底层 API 传原始 id，并优先使用段内嵌的 content。
        """
        # 优先用段内嵌内容（NapCat 有时直接带节点）
        inner_content = getattr(forward_seg, 'content', None)
        if inner_content:
            parts = []
            for node in inner_content[:5]:
                nickname = getattr(node, 'nickname', '未知')
                node_content = getattr(node, 'content', None)
                texts = []
                if node_content:
                    for seg in node_content:
                        seg_type = self._seg_type(seg)
                        if seg_type == 'text':
                            texts.append(str(getattr(seg, 'text', '')))
                        elif seg_type == 'image':
                            texts.append('[图片]')
                parts.append(f"{nickname}:{''.join(texts)[:30]}")
            summary = "; ".join(parts) if parts else "[合并转发]"
            return f"[合并转发:{summary}]"

        forward_id = str(getattr(forward_seg, 'id', '') or '')
        if not forward_id:
            return "[合并转发]"
        try:
            # 绕过框架 int(message_id) 转换，直接调底层 API 传原始 id
            raw_api = getattr(self.api.qq, '_api', None)
            if raw_api is not None and hasattr(raw_api, '_call_data'):
                data = await raw_api._call_data("get_forward_msg", {"message_id": forward_id})
            else:
                data = await self.api.qq.query.get_forward_msg(message_id=forward_id)
            msgs = (data or {}).get("messages", []) if isinstance(data, dict) else getattr(data, 'messages', [])
            parts = []
            for m in msgs[:5]:
                sender = m.get("sender", {}) if isinstance(m, dict) else getattr(m, 'sender', None)
                nickname = sender.get("nickname", '未知') if isinstance(sender, dict) else getattr(sender, 'nickname', '未知')
                content = m.get("content", '') if isinstance(m, dict) else getattr(m, 'content', '') or getattr(m, 'raw_message', '')
                if isinstance(content, list):
                    content = ' '.join(str(c) for c in content)
                parts.append(f"{nickname}:{str(content)[:30]}")
            summary = "; ".join(parts)
            if len(msgs) > 5:
                summary += f"...(共{len(msgs)}条)"
            return f"[合并转发:{summary}]"
        except Exception as e:
            LOG.error("合并转发内容获取失败: %s", e)
            return "[合并转发]"

    async def _message_to_readable(self, event, describe_images: bool = True) -> str:
        """将消息转换为可读文本，格式：昵称:内容（图片生成描述，合并转发获取摘要）

        `describe_images=False` 时图片/语音只记 `[图片]` / `[语音]`，不调视觉模型
        （限制模式的群里没被叫到时不该花这份钱，历史里留个占位就够了）。
        """
        parts = []
        for seg in event.message:
            seg_type = self._seg_type(seg)
            if seg_type == 'text':
                text = getattr(seg, 'text', '')
                if text:
                    parts.append(text)
            elif seg_type == 'at':
                user_id = getattr(seg, 'user_id', '')
                parts.append(f'@{user_id}')
            elif seg_type == 'reply':
                parts.append('[回复]')
            elif seg_type == 'image':
                image_url = getattr(seg, 'url', None)
                # bot自己发的图片不调用视觉模型识别，直接标记[图片]，节约token
                sender_id = str(getattr(event, 'user_id', ''))
                bot_id = str(getattr(event, 'self_id', ''))
                if sender_id == bot_id:
                    parts.append('[图片]')
                elif not describe_images:
                    parts.append('[图片]')
                else:
                    # 图片识别CD：同一用户5秒内只识别一次，防止刷屏浪费token
                    uid = sender_id
                    now = time.time()
                    last_time = self.last_image_describe_time.get(uid, 0)
                    if now - last_time < 5:
                        # CD内，不调用视觉模型，直接标记[图片]
                        parts.append('[图片]')
                    else:
                        # 超过CD，识别并更新时间戳
                        self.last_image_describe_time[uid] = now
                        image_file = getattr(seg, 'file', None)
                        desc = await self._describe_image(image_url, image_file)
                        parts.append(desc)
            elif seg_type == 'record':
                audio_url = getattr(seg, 'url', None)
                sender_id = str(getattr(event, 'user_id', ''))
                bot_id = str(getattr(event, 'self_id', ''))
                if sender_id == bot_id:
                    # bot自己发的语音不调用模型转写，直接标记[语音]
                    parts.append('[语音]')
                elif not describe_images:
                    parts.append('[语音]')
                else:
                    # 语音转写CD：同一用户5秒内只转写一次，防止刷屏浪费token
                    uid = sender_id
                    now = time.time()
                    last_time = self.last_image_describe_time.get(uid, 0)
                    if now - last_time < 5:
                        parts.append('[语音]')
                    else:
                        self.last_image_describe_time[uid] = now
                        desc = await self._describe_audio(audio_url)
                        parts.append(desc)
            elif seg_type == 'video':
                parts.append('[视频]')
            elif seg_type == 'file':
                file_name = getattr(seg, 'file_name', '') or getattr(seg, 'file', '')
                parts.append(f'[文件:{file_name}]' if file_name else '[文件]')
            elif seg_type == 'face':
                parts.append('[表情]')
            elif seg_type == 'forward':
                content = await self._get_forward_content(seg)
                parts.append(content)
            elif seg_type in ('json', 'xml'):
                parts.append('[卡片消息]')
            elif seg_type == 'node':
                parts.append('[合并转发节点]')
            else:
                if seg_type:
                    parts.append(f'[{seg_type}]')
        content = ''.join(parts).strip()
        return content if content else '[非文本消息]'

    # ----------------------------------------------------------
    # 活跃期消息合并（inbound debounce：同用户短时连续消息合并成一条处理）
    # ----------------------------------------------------------

    async def _buffer_group_msg(self, gid: str, uid: str, text: str):
        """将活跃期消息放入合并缓冲，重置防抖窗口

        同一用户在窗口内连发的消息会被合并成一条；不同用户的消息会先冲刷
        当前缓冲（不等窗口结束）。
        """
        pending = self._pending_group_msgs.get(gid)
        if pending and pending["uid"] == uid:
            # 同一用户：追加文本，重置窗口
            pending["texts"].append(text)
            task = pending["task"]
            if task and not task.done():
                task.cancel()
            pending["task"] = asyncio.create_task(
                self._delayed_flush(gid, self._merge_window_secs)
            )
            return
        # 不同用户或首次：先冲刷现有缓冲
        if pending:
            self._flush_group_msg(gid)
        self._pending_group_msgs[gid] = {
            "uid": uid,
            "texts": [text],
            "task": asyncio.create_task(
                self._delayed_flush(gid, self._merge_window_secs)
            ),
        }

    async def _delayed_flush(self, gid: str, delay: float):
        """防抖窗口结束，冲刷该群的合并缓冲"""
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        self._flush_group_msg(gid)

    def _flush_group_msg(self, gid: str):
        """合并缓冲中的消息并交给 AI 处理（异步触发，不阻塞消息循环）"""
        pending = self._pending_group_msgs.pop(gid, None)
        if not pending:
            return
        texts = pending["texts"]
        uid = pending["uid"]
        if not texts:
            return
        merged = "".join(texts).strip()
        if not merged:
            return
        LOG.info(f"活跃期合并: 群{gid} 用户{uid} {len(texts)}条消息 -> \"{merged[:80]}\"")
        asyncio.create_task(self._process_merged_message(gid, uid, merged))

    async def _process_merged_message(self, gid: str, uid: str, merged_text: str):
        """处理合并后的消息：LLM 判断是否值得回复，值得则走完整聊天流程"""
        try:
            base_url = str(self.get_config("deepseek_base_url") or "")
            api_key = str(self.get_config("deepseek_api_key") or "")
            if not base_url or not api_key:
                return

            # 发言间隔：这个群刚说过话就先憋着（合并缓冲是"主动接话"路径）
            _gap = self._speak_gap_left(gid)
            if _gap > 0:
                LOG.info("[发言间隔] 群 %s 距上次发言还有 %.1f 秒，合并消息这条先不接", gid, _gap)
                return

            # LLM 自主判断：这条合并消息是否值得回复（避免bot每条都回）
            if not await _ai(ai_judge_should_reply, merged_text, base_url, api_key):
                LOG.info(f"活跃期静默: 群{gid} 用户{uid} 不值得回复")
                # 静默也要延续活跃窗口和冷却，避免用户发完消息后bot还在活跃期持续等待
                if (gid, uid) in self.active_sessions:
                    self.active_sessions[(gid, uid)] = time.time() + 30
                self.last_chat_time[uid] = time.time()
                return

            # 值得回复 → 完整聊天（复用纯文本聊天路径）
            # 历史长度由 _add_to_history 统一管（15k 才裁），这里不要再截短，
            # 否则每次都从前面削一刀，前缀缓存全废
            history_text = self._get_history(gid)

            members_desc = await self._get_group_members_desc(gid)
            _echo_src = merged_text
            merged_text, _ai_kw = await self._prepare_reply(merged_text)
            if _ai_kw:
                # 合并消息这条路没有 event 对象，给播报一个只带群号的轻量壳子
                self._start_hard_progress(_GroupRef(gid), gid, True)
            ans_result = await _ai(darling_chat_text,
                prompt=merged_text,
                base_url=base_url,
                api_key=api_key,
                history_text=history_text,
                enable_web_search=True,
                group_members_desc=members_desc,
                **_ai_kw
            )
            if not ans_result:
                self._stop_hard_progress(gid)
                return

            # 去除思考标签 + 确保喵~后缀（活人感模式下短梗/反问保留原味）
            ans_result = extract_after_think_tag(ans_result, _echo_src)
            ans_result = ensure_meow_tail(ans_result, allow_bare=human_style_enabled())

            # 解析 AI 回复中的 @ 标记
            clean_text, at_qqs = self._parse_at_mentions(ans_result, gid)
            # 发送回复（无引用，人类化逐条）
            await self._send_text_messages_group_only(gid, uid, clean_text, at_qqs)

            # 保存机器人回复到历史
            self._add_to_history(gid, "", "喵喵", ans_result, is_bot=True)

            # 延续活跃窗口 + 冷却（按群区分）
            if (gid, uid) in self.active_sessions:
                self.active_sessions[(gid, uid)] = time.time() + 30
            self.last_chat_time[uid] = time.time()
        except Exception as e:
            LOG.error(f"合并消息处理失败: {e}")
            traceback.print_exc()

    async def _send_text_messages_group_only(self, gid: str, uid: str, text: str,
                                             at_user_ids: List[str] = None):
        """将文本按喵~分割成多条消息，逐条发送（群聊专用，无需event对象）

        与 _send_text_messages 行为一致：不带引用、随机间隔、@段放首条。
        合并缓冲处理时没有 event 对象，改用 gid/uid 直接发送。
        """
        self._stop_hard_progress(str(gid))
        if at_user_ids is None:
            at_user_ids = []
        text = strip_bot_prefix(text)
        sentences = split_into_sentences(text)
        if not sentences:
            return
        for i, sentence in enumerate(sentences):
            if i > 0:
                await asyncio.sleep(random.uniform(0.8, 2.0))
            message = []
            if i == 0 and at_user_ids:
                for qq in at_user_ids:
                    message.append({"type": "at", "data": {"qq": str(qq)}})
                # QQ 里手动 @ 之后会跟一个空格，补上避免「@昵称正文」粘在一起
                message.append({"type": "text", "data": {"text": " "}})
            message.append({"type": "text", "data": {"text": sentence}})
            try:
                await self.api.qq.messaging.send_group_msg(str(gid), message)
                self._bot_last_reply[str(gid)] = time.time()
                self._note_bot_speech(gid)
            except Exception as e:
                LOG.error("逐条发送消息失败（第%d条）: %s", i + 1, e)

    # ----------------------------------------------------------
    # 解除限制模式（该群所有消息由喵喵自主判断要不要接话）
    # ----------------------------------------------------------

    # 开启/关闭的命令词：去掉"喵"、空格、波浪线后做包含匹配，并限制长度防误触
    _UNLIMITED_OFF_WORDS = (
        "关闭解除限制", "取消解除限制", "解除限制关闭", "解除限制关",
        "关闭无限制", "退出解除限制", "恢复限制",
    )
    _UNLIMITED_ON_WORDS = ("解除限制", "无限制模式")
    _UNLIMITED_STATUS_WORDS = ("解除限制状态", "解除限制查询", "无限制状态", "解除限制开了吗")

    def _unlimited_groups(self) -> Dict[str, dict]:
        groups = self.data.get("unlimited_groups")
        if not isinstance(groups, dict):
            groups = {}
            self.data["unlimited_groups"] = groups
        return groups

    # ---------- 手动控制文件（unlimited_control.yaml）----------

    def _control_file(self) -> str:
        """控制文件的绝对路径（插件数据目录下）"""
        return os.path.abspath(os.path.join(str(self.workspace), _UNLIMITED_CONTROL_NAME))

    def _unlimited_from_data(self, group_id) -> bool:
        """兜底判定：只看 data.json（控制文件缺失/读不了时用）

        1. 该群有显式 enabled 记录 → 用它；
        2. 旧格式记录（只有 since/by）→ **按关闭处理**并就地迁移；
        3. 没有任何记录 → 用配置 unlimited_mode_default。
        """
        info = self._unlimited_groups().get(str(group_id))
        if isinstance(info, dict):
            if "enabled" in info:
                return bool(info.get("enabled"))
            info["enabled"] = False
            LOG.warning("[解除限制模式] 群 %s 的记录是旧格式（没有 enabled），已按关闭处理并迁移",
                        group_id)
            try:
                self._save_data()
            except Exception as e:
                LOG.error("迁移旧格式解除限制记录失败: %s", e)
            return False
        if info is not None:
            LOG.warning("[解除限制模式] 群 %s 的记录格式异常（%r），按关闭处理", group_id, info)
            return False
        try:
            return bool(self.get_config("unlimited_mode_default"))
        except Exception:
            return False

    @staticmethod
    def _to_bool(value) -> bool:
        """把 true/false、1/0、开/关 之类都转成 bool"""
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes", "y", "on", "开", "开启", "是")
        return bool(value)

    def _read_control(self) -> Optional[Tuple[bool, Dict[str, bool]]]:
        """读控制文件，返回 (default, {群号: 开关})；读不了返回 None"""
        path = self._control_file()
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
        except FileNotFoundError:
            return None
        except Exception as e:
            LOG.warning("[解除限制] 控制文件读不了（%s），先沿用上一次的设置", e)
            return None

        doc = None
        try:
            import yaml
            doc = yaml.safe_load(raw)
        except Exception:
            try:
                doc = json.loads(raw)
            except Exception as e:
                LOG.warning("[解除限制] 控制文件格式不对，应该是 YAML（key: value）：%s", e)
                return None
        if doc is None:
            doc = {}
        if not isinstance(doc, dict):
            LOG.warning("[解除限制] 控制文件最外层应该是 default / groups 两个键")
            return None

        default = self._to_bool(doc.get("default", False))
        groups: Dict[str, bool] = {}
        raw_groups = doc.get("groups")
        if isinstance(raw_groups, dict):
            for k, v in raw_groups.items():
                gid = str(k).strip()
                if gid:
                    groups[gid] = self._to_bool(v)
        elif isinstance(raw_groups, list):
            # 也支持只列"要开的群"：groups 写成列表，列表里的都当开启
            for item in raw_groups:
                gid = str(item).strip()
                if gid:
                    groups[gid] = True
        elif raw_groups is not None:
            LOG.warning("[解除限制] groups 应该写成「群号: true/false」的形式，已忽略")
        return default, groups

    def _write_control(self, default: bool, groups: Dict[str, bool],
                       names: Optional[Dict[str, str]] = None) -> None:
        """把状态写回控制文件（原子写）"""
        path = self._control_file()
        lines = [_UNLIMITED_CONTROL_HEADER.rstrip(), "", "# ↓↓↓ 从这里往下改 ↓↓↓", "",
                 "default: %s" % ("true" if default else "false"), "", "groups:"]
        if groups:
            for gid in sorted(groups):
                line = '  "%s": %s' % (gid, "true" if groups[gid] else "false")
                name = (names or {}).get(gid)
                if name:
                    line += "   # %s" % str(name).replace("\n", " ").strip()[:24]
                lines.append(line)
        else:
            lines.append("  # 想给某个群单独开口，就照这个样子加一行：")
            lines.append('  # "100000000": true')
        text = "\n".join(lines).rstrip() + "\n"
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        self._control_cache = (bool(default), dict(groups))
        try:
            self._control_mtime = os.path.getmtime(path)
        except OSError:
            self._control_mtime = -1.0

    def _ensure_control_file(self) -> None:
        """控制文件不存在时，按当前状态生成一份（方便主人直接改）"""
        if os.path.exists(self._control_file()):
            return
        groups = {str(g): self._unlimited_from_data(g) for g in self._unlimited_groups()}
        try:
            default = bool(self.get_config("unlimited_mode_default"))
        except Exception:
            default = False
        self._write_control(default, groups)
        LOG.info("[解除限制] 已生成手动控制文件：%s（改完保存即可，不用重启）",
                 self._control_file())

    async def _annotate_control_file(self) -> None:
        """给控制文件里的每个群号补上群名注释（只为好看好找，失败就跳过）"""
        try:
            state = self._unlimited_state()
            if state is None:
                return
            default, groups = state
            raw = await self.api.qq.query.get_group_list()
            names: Dict[str, str] = {}
            for item in raw or []:
                gid = str(getattr(item, "group_id", "") or "")
                name = str(getattr(item, "group_name", "") or "")
                if gid and name:
                    names[gid] = name
            if not names:
                return
            merged = dict(groups)
            for gid in names:
                merged.setdefault(gid, bool(default))
            self._write_control(default, merged, names=names)
            LOG.info("[解除限制] 控制文件已标注 %d 个群名：%s", len(names), self._control_file())
        except Exception as e:
            LOG.debug("[解除限制] 标注群名失败（不影响开关功能）：%s", e)

    def _unlimited_state(self) -> Optional[Tuple[bool, Dict[str, bool]]]:
        """控制文件的当前内容（带 mtime 缓存，文件改了就自动重读）"""
        path = self._control_file()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = -1.0
        cache = getattr(self, "_control_cache", None)
        if cache is not None and mtime == getattr(self, "_control_mtime", -1.0):
            return cache
        got = self._read_control()
        if got is None:
            return cache  # 读失败：沿用上一次；第一次就失败则 None（走 data 兜底）
        default, groups = got
        if cache != (default, groups):
            LOG.info("[解除限制] 读到控制文件：默认=%s，单独指定 %d 个群",
                     "解除限制" if default else "限制模式", len(groups))
        self._control_cache = (default, groups)
        self._control_mtime = mtime
        self._mirror_control_to_data(default, groups)
        return self._control_cache

    def _mirror_control_to_data(self, default: bool, groups: Dict[str, bool]) -> None:
        """把控制文件的状态同步进 data.json（群内查询用，也留个记录）"""
        mirror = self._unlimited_groups()
        changed = False
        for gid, on in groups.items():
            cur = mirror.get(gid)
            if not isinstance(cur, dict):
                cur = {"since": time.time(), "by": "control-file"}
                mirror[gid] = cur
                changed = True
            if bool(cur.get("enabled")) != bool(on):
                cur["enabled"] = bool(on)
                cur["since"] = time.time()
                cur["by"] = str(cur.get("by") or "control-file")
                changed = True
        if changed:
            try:
                self._save_data()
            except Exception as e:
                LOG.error("[解除限制] 同步控制文件到 data.json 失败：%s", e)

    def _is_unlimited(self, group_id) -> bool:
        """该群是否处于解除限制模式

        优先级：
        1. 手动控制文件 unlimited_control.yaml（主人可直接编辑，保存后下一条群消息生效）；
        2. 文件里没单独列出的群 → 用文件里的 default；
        3. 文件不存在/读不了 → 退回 data.json（旧逻辑，旧格式记录按关闭处理）。
        """
        state = self._unlimited_state()
        if state is not None:
            default, groups = state
            gid = str(group_id)
            if gid in groups:
                return bool(groups[gid])
            return bool(default)
        return self._unlimited_from_data(group_id)

    def _match_unlimited_command(self, text: str) -> Optional[bool]:
        """识别开启/关闭解除限制模式的命令

        Returns:
            True = 开启；False = 关闭；None = 不是这条命令
        """
        t = re.sub(r"[\s~～∽∼〰˜]+", "", text or "")
        t = t.replace("喵", "").lstrip("/／")
        if not t or len(t) > 14:
            return None
        if any(k in t for k in self._UNLIMITED_OFF_WORDS):
            return False
        if any(k in t for k in self._UNLIMITED_ON_WORDS):
            return True
        return None

    def _match_unlimited_status(self, text: str) -> bool:
        """识别"查询解除限制模式状态"的命令（必须比开关命令先判断）"""
        t = re.sub(r"[\s~～∽∼〰˜]+", "", text or "")
        t = t.replace("喵", "").lstrip("/／")
        if not t or len(t) > 16:
            return False
        return any(k in t for k in self._UNLIMITED_STATUS_WORDS)

    def _can_toggle_unlimited(self, event) -> bool:
        """只有主人（good_id）/ 群主 / 群管理员能开关解除限制模式"""
        uid = str(getattr(event, "user_id", "") or "")
        master = str(self.get_config("good_id") or "")
        if master and uid == master:
            return True
        try:
            role = str(getattr(event.sender, "role", "") or "")
        except Exception:
            role = ""
        return role in ("owner", "admin")

    def _set_unlimited(self, group_id, enabled: bool, by: str = "") -> None:
        """开关解除限制模式并立即落盘（重启后保留）"""
        groups = self._unlimited_groups()
        gid = str(group_id)
        # 显式记录 enabled，这样即使以后把 unlimited_mode_default 改成 True，
        # 之前手动关掉的群也不会在重启后被重新打开
        groups[gid] = {
            "enabled": bool(enabled),
            "since": time.time(),
            "by": str(by),
        }
        self._unlimited_last_reply.pop(gid, None)
        self._unlimited_pending.pop(gid, None)
        self._save_data()
        # 同步写进控制文件：让 unlimited_control.yaml 始终是"唯一真相"，
        # 主人打开文件就能看到所有群的真实状态
        state = self._unlimited_state()
        default = state[0] if state else False
        ctl_groups = dict(state[1]) if state else {}
        ctl_groups[gid] = bool(enabled)
        try:
            self._write_control(default, ctl_groups)
        except Exception as e:
            LOG.error("[解除限制] 写控制文件失败：%s", e)
        LOG.info("[解除限制模式] 群 %s %s（操作人 %s），已写入 data.json 与控制文件",
                 gid, "开启" if enabled else "关闭", by or "未知")

    @staticmethod
    def _unlimited_passive(unlimited_mode, is_at_bot, starts_with_mm,
                           starts_with_mmm, is_user_active) -> bool:
        """解除限制模式下，这条消息是否属于"被动触发"（没人点名，靠喵喵自己判断）"""
        if not unlimited_mode:
            return False
        if is_at_bot or starts_with_mm or starts_with_mmm or is_user_active:
            return False
        return True

    @classmethod
    def _unlimited_needs_judge(cls, unlimited_mode, has_image, is_at_bot,
                               starts_with_mm, starts_with_mmm, is_user_active) -> bool:
        """是否需要跑"要不要接话"的判定：被动触发、且不是纯图片消息"""
        if not cls._unlimited_passive(unlimited_mode, is_at_bot, starts_with_mm,
                                      starts_with_mmm, is_user_active):
            return False
        return not has_image

    @classmethod
    def _pending_follow_needs_judge(cls, has_pending_image, has_text,
                                    is_at_bot, starts_with_mm, starts_with_mmm) -> bool:
        """「先发图、紧接着又说话」要不要先判一下？

        以前是一律算"有图要看"，直接回复；实测这样太吵：他可能只是自己感慨一句。
        现在改成默认交给模型看情景判断，只有 @ 它 / 叫"喵喵"（明确在跟它说话）才免判。
        """
        if not has_pending_image or not has_text:
            return False
        return not (is_at_bot or starts_with_mm or starts_with_mmm)

    # 技术/排障类话题的关键词：这类对话群里往往是你一句我一句在互相排查，
    # 喵喵插话又帮不上忙，还显得在刷屏，所以提示词里会额外叮嘱它少开口
    _UNLIMITED_TECH_HINTS = (
        "404", "403", "500", "502", "503", "报错", "错误", "异常", "崩溃", "闪退",
        "日志", "堆栈", "traceback", "梯子", "代理", "机场", "订阅", "翻墙", "科学上网",
        "vpn", "clash", "v2ray", "ssr", "节点", "内核", "固件", "抓包",
        "接口", "api", "token", "密钥", "配置", "部署", "依赖", "环境变量", "编译",
        "脚本", "正则", "数据库", "服务器", "端口", "域名", "证书", "dns", "路由",
        "python", "node", "npm", "pip", "git", "docker", "json", "yaml", "http",
        "超时", "乱码", "编码", "插件", "框架",
    )

    @classmethod
    def _looks_technical(cls, text: str) -> bool:
        """粗判这条消息是不是技术/排障话题（只看关键词，不调模型）"""
        t = (text or "").lower()
        return any(k in t for k in cls._UNLIMITED_TECH_HINTS)

    @staticmethod
    def _is_silent_reply(text) -> bool:
        """模型是否选择了"这次不接"（发言节奏提示词允许它只回 SKIP）"""
        t = (text or "").strip()
        if not t:
            return True
        core = t.strip("。.!！?？~～ \t\r\n【】[]（）()")
        up = core.upper()
        if up in ("SKIP", "NO_REPLY", "不接话", "不说话", "跳过", ""):
            return True
        # 模型偶尔会写成 "SKIP喵~" / "SKIP（这次不接）"：短且以 SKIP 开头就算沉默，
        # 但 "SKIPPER 是什么" 这种正常句子不能误伤
        return up.startswith("SKIP") and len(core) <= 8

    def _note_bot_speech(self, group_id) -> None:
        """记一笔"喵喵在这个群说过话"（只保留最近 10 分钟，用于发言节奏提示）"""
        gid = str(group_id)
        now = time.time()
        times = self._speech_times.setdefault(gid, [])
        times.append(now)
        cutoff = now - 600.0
        if len(times) > 40 or (times and times[0] < cutoff):
            self._speech_times[gid] = [t for t in times if t >= cutoff]

    def _speech_counts(self, group_id) -> Tuple[int, int]:
        """返回 (最近 10 分钟发言次数, 最近 1 分钟发言次数)"""
        now = time.time()
        times = [t for t in self._speech_times.get(str(group_id), []) if now - t <= 600.0]
        if times:
            self._speech_times[str(group_id)] = times
        return len(times), len([t for t in times if now - t <= 60.0])

    def _speech_budget(self) -> Tuple[int, int, float]:
        """读取发言节奏配置：(10 分钟上限, 1 分钟上限, 硬兜底倍数)"""
        def _int(key, default):
            try:
                return max(1, int(self.get_config(key) or default))
            except Exception:
                return default
        try:
            mult = float(self.get_config("unlimited_budget_hard_mult") or 2.0)
        except Exception:
            mult = 2.0
        return (_int("unlimited_budget_10min", 14),
                _int("unlimited_budget_1min", 3),
                max(1.0, mult))

    def _speech_hard_cap_hit(self, group_id) -> bool:
        """兜底：模型要是完全无视提示词，超过"上限×倍数"就这次不发（防止刷屏失控）"""
        if not bool(self.get_config("unlimited_budget_enabled", True)):
            return False
        limit10, limit1, mult = self._speech_budget()
        n10, n1 = self._speech_counts(group_id)
        return n10 >= limit10 * mult or n1 >= max(2, int(limit1 * mult))

    def _speech_budget_hint(self, group_id, extra_note: str = "") -> str:
        """把"最近的发言次数"编成一段提示词，交给模型自己决定要不要开口

        这是"解除限制模式"的发言节奏控制：不再用随机概率硬卡（那样很生硬，
        该接的不接、不该接的乱接），而是把事实和规矩告诉模型，让它像人一样取舍。
        """
        if not bool(self.get_config("unlimited_budget_enabled", True)):
            return extra_note.strip()
        limit10, limit1, _mult = self._speech_budget()
        n10, n1 = self._speech_counts(group_id)
        if n1 >= limit1:
            state = ("你这一分钟已经说够了，除非有人直接问你或者明确要你回答，否则这次别开口；"
                     "就算开口也只说一句很短的话（不超过 15 个字），别展开")
        elif n10 >= limit10:
            state = "你这十分钟说得有点多了，没什么特别值得接的就先别插话；真要接也只说一两句短的"
        elif n10 >= int(limit10 * 0.7):
            state = "你最近话不少了，挑真的想接的再说"
        else:
            state = "现在还不算吵，想接就接"
        # 只有"已经说得不少了"的时候才提示它可以沉默（不然本来就不吵的群也会一起闭嘴）
        allow_skip = (n1 >= limit1) or (n10 >= max(1, int(limit10 * 0.7)))
        hint = (
            "【发言节奏（自己拿捏，别机械遵守）】这个群里你最近 10 分钟说过 {n10} 次话"
            "（建议上限 {l10} 次），最近 1 分钟说过 {n1} 次（建议上限 {l1} 次）。\n"
            "当前状态：{state}\n"
            "判断标准：有人点你的名字、直接问你问题、或者明确要你回答/互动时，可以突破这个频率；"
            "只是群友之间闲聊、别人在互相解决问题（尤其报错、配置、代码、梯子这类技术话题）时，"
            "就算还没到上限也宁可少说两句。不要为了刷存在感硬接。"
        ).format(n10=n10, n1=n1, l10=limit10, l1=limit1, state=state)
        if allow_skip:
            hint += (
                "\n重要：这一次你真的可以不说话。如果你判断不需要你插话，"
                "就只输出 SKIP 这五个大写字母（不要加喵~、不要写理由、不要加任何别的字）。"
                "这不违反人设，是允许的，喵喵会自动保持沉默，群里看不到 SKIP。"
            )
        if extra_note:
            hint += "\n" + extra_note.strip()
        return hint

    def _speak_gap_left(self, group_id) -> float:
        """距离"可以再次发言"还剩多少秒（0 表示现在就能说）

        规则：同一个群里，喵喵两次主动发言之间至少隔 ``reply_min_gap`` 秒（默认 15）。
        被 @ / 叫"喵喵" 属于明确叫它，不走这个限制（调用方自己跳过）。
        """
        try:
            gap = float(self.get_config("reply_min_gap") or 0)
        except Exception:
            gap = 0.0
        if gap <= 0:
            return 0.0
        last = float(self._bot_last_reply.get(str(group_id)) or 0)
        if not last:
            return 0.0
        left = gap - (time.time() - last)
        return left if left > 0 else 0.0

    # 同一波消息的窗口（秒）：这么近的第二条 @ / 点名消息不再单独回一遍
    _BURST_GUARD = 3.0
    # LLM 开始处理后，前 15 秒不接同一会话的新消息；过了这 15 秒允许并发接新对话
    _INFLIGHT_EXCLUSIVE = 15.0

    # 困难任务的即时回应 / 进度提醒
    _HARD_ACK_TEXT = "喵喵在想…这题有点难，可能要一会儿喵~"
    _HARD_REMIND_TEXT = "喵喵还在想呢，再等喵喵几分钟喵~"
    _HARD_REMIND_EVERY = 180.0
    _HARD_REMIND_MAX = 4

    @staticmethod
    def _session_key(event, is_group: bool) -> str:
        """会话键：群聊用群号，私聊用 QQ 号（和 _speak_slot / _bot_last_reply 一致）"""
        return str(event.group_id) if is_group else str(event.user_id)

    def _speak_block_info(self, group_id) -> tuple:
        """被挡下时，告诉调用方到底卡在哪一道闸，以及还要等几秒

        返回 ("inflight", 秒) 表示"上一条还在生成，独占窗口没结束"；
        返回 ("cd", 秒) 表示"刚发过话，还在 reply_min_gap 冷却里"。
        原来只打印冷却剩余秒数，遇到 inflight 拦截时会打印"还有 0.0 秒"，
        看起来像自相矛盾的 bug，其实是被另一道闸挡了。
        """
        key = str(group_id)
        now = time.time()
        started = float(self._inflight.get(key) or 0.0)
        if started and (now - started) < self._INFLIGHT_EXCLUSIVE:
            return ("inflight", self._INFLIGHT_EXCLUSIVE - (now - started))
        return ("cd", self._speak_gap_left(group_id))

    def _reserve_speak_slot(self, group_id, at_request: bool = False) -> float:
        """抢本轮发言名额（同步执行，中间没有 await，天然原子）

        原来只看 ``_bot_last_reply``（真正发出去的时刻），两条消息在第一条生成期间
        同时到达时会双双通过检查、各回一条，看起来像"无视 15 秒间隔"。
        现在两道闸：

        1. 正在生成中（``_inflight``）：开始处理后前 15 秒内，同一会话的新消息一律不接；
           超过 15 秒说明模型还在慢慢想，这时允许别的对话并发进来（不必干等）。
        2. 冷却：每条消息处理完之后，和以前一样按 ``reply_min_gap`` 起 15 秒 CD。

        Returns:
            拿到名额的时间戳（用它去 :meth:`_finish_inflight` 收尾）；0.0 = 拒绝
        """
        key = str(group_id)
        now = time.time()
        started = float(self._inflight.get(key) or 0.0)
        if started and (now - started) < self._INFLIGHT_EXCLUSIVE:
            return 0.0
        slot = float(self._speak_slot.get(key) or 0.0)
        if at_request:
            # 被 @ / 点名：不守 15 秒冷却，但同一波连发只回一次
            if slot and (now - slot) < self._BURST_GUARD:
                return 0.0
        else:
            try:
                gap = float(self.get_config("reply_min_gap") or 0)
            except Exception:
                gap = 0.0
            # 只看"真正发出去的时刻"：正在生成的那条由上面的 inflight 窗口管，
            # 不能再拿 _speak_slot（开始处理的时间）来算，否则模型想得久一点，
            # 冷却会一直卡着，15 秒后也接不进新对话。
            last = float(self._bot_last_reply.get(key) or 0)
            if gap > 0 and last and (now - last) < gap:
                return 0.0
        self._speak_slot[key] = now
        self._inflight[key] = now
        return now

    def _release_speak_slot(self, key, token: float) -> None:
        """处理提前结束（不回话 / 判定静默 / 出错）：把名额和独占窗口一起还回去

        否则这条虽然已经处理完了，独占窗口还会继续挂 15 秒，
        后面的消息会被误挡成"上一条还在处理"。
        """
        k = str(key)
        if token and float(self._speak_slot.get(k) or 0.0) == float(token):
            self._speak_slot.pop(k, None)
        self._finish_inflight(k, token)

    def _finish_inflight(self, key, token: float) -> None:
        """这次处理结束，把"正在生成"标记摘掉（只摘自己那一次，避免误删并发的那条）"""
        k = str(key)
        if token and float(self._inflight.get(k) or 0.0) == float(token):
            self._inflight.pop(k, None)

    async def _hard_task_progress(self, event, key: str, is_group: bool) -> None:
        """困难任务进度播报：先回一句"喵喵在想…"，之后每 3 分钟提醒一次"""
        try:
            await self._send_text_messages(
                event, self._HARD_ACK_TEXT, is_group=is_group, progress=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            LOG.warning("[困难任务] 即时回应发送失败: %s", e)
        for _ in range(self._HARD_REMIND_MAX):
            await asyncio.sleep(self._HARD_REMIND_EVERY)
            try:
                await self._send_text_messages(
                    event, self._HARD_REMIND_TEXT, is_group=is_group, progress=False)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                LOG.warning("[困难任务] 进度提醒发送失败: %s", e)

    def _start_hard_progress(self, event, key: str, is_group: bool) -> None:
        """困难任务开始跑之前调用：起一个后台任务做即时回应 + 每 3 分钟提醒"""
        self._stop_hard_progress(key)
        task = asyncio.create_task(self._hard_task_progress(event, key, is_group))
        self._progress_tasks[str(key)] = task
        LOG.info("[困难任务] 已起进度播报（每 %.0f 秒提醒一次）", self._HARD_REMIND_EVERY)

    def _stop_hard_progress(self, key: str) -> None:
        """正式回复发出 / 放弃回复时把播报任务停掉"""
        task = self._progress_tasks.pop(str(key), None)
        if task and not task.done():
            task.cancel()

    def _reply_ai_kwargs(self, prompt: str) -> Dict[str, Any]:
        """困难任务 → pro 模型 + 强制开思考 + 调大超时和 token 预算

        普通闲聊返回空 dict，调用方原样走默认（lite 模型、智能分流）。
        判定用的 ``looks_hard_task`` 是粗筛：写代码/报错/贴代码块/长消息等。
        """
        if not self.get_config("hard_task_pro"):
            return {}
        if not looks_hard_task(prompt):
            return {}
        model = str(self.get_config("hard_task_pro_model") or "").strip() or DEFAULT_PRO_CHAT_MODEL
        try:
            timeout = float(self.get_config("hard_task_timeout") or 900)
        except Exception:
            timeout = 900.0
        try:
            max_tokens = int(self.get_config("hard_task_max_tokens") or 32768)
        except Exception:
            max_tokens = 32768
        LOG.info("[困难任务] 切 pro 模型 %s（思考开启，超时 %.0fs，token 上限 %s）",
                 model, timeout, max_tokens)
        return {
            "model_id": model,
            "thinking": True,
            "timeout": timeout,
            "max_output_tokens": max_tokens,
        }

    async def _reply_ai_kwargs_checked(self, prompt: str) -> Dict[str, Any]:
        """粗筛命中困难任务后，再用小模型确认一次，避免闲聊被切成 900 秒思考

        只有粗筛命中才会多花这一趟（qwen3.6-flash、关思考、几十个 token），
        没命中的普通消息照旧直接返回，不增加延迟。
        """
        kwargs = self._reply_ai_kwargs(prompt)
        if not kwargs or not self.get_config("hard_task_judge"):
            return kwargs
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        if not base_url or not api_key:
            return kwargs
        judge_model = (str(self.get_config("hard_task_judge_model") or "").strip()
                       or DEFAULT_SIMPLE_MODEL)
        ok = await asyncio.to_thread(
            ai_judge_hard_task, prompt, base_url, api_key, judge_model)
        if ok:
            LOG.info("[困难任务] 二次判定：确实需要（%s）", judge_model)
            return kwargs
        # 二次判定也会看走眼（实测把"调试…去这个页面再做一遍这个题"判成闲聊），
        # 长指令 + 明确的干活词再保一道，别因为一次误判把真活降级
        text = (prompt or "").strip()
        if len(text) >= 40 and any(w in text for w in _HARD_TASK_KEEP_WORDS):
            LOG.info("[困难任务] 二次判定说不难，但消息较长且含明确任务词，仍按困难处理")
            return kwargs
        LOG.info("[困难任务] 二次判定：只是闲聊，保持默认模型（%s）", judge_model)
        return {}

    _ISEARCH_COOLDOWN = 60.0

    def _schedule_identify_followup(self, event, gid, image_url, image_path,
                                    seen_fact: str, is_group: bool = True) -> None:
        """认角色回完话之后，在后台再跑一次"图搜图"，不占用回复时间"""
        key = str(gid)
        now = time.time()
        if now - float(self._isearch_pending.get(key) or 0) < self._ISEARCH_COOLDOWN:
            return
        self._isearch_pending[key] = now
        try:
            asyncio.create_task(self._identify_followup(
                event, key, image_url, image_path, seen_fact, is_group))
        except Exception as exc:  # noqa: BLE001
            LOG.info("[图搜] 没能启动补正任务（%s）", str(exc)[:100])

    async def _identify_followup(self, event, key: str, image_url: str, image_path,
                                 seen_fact: str, is_group: bool) -> None:
        """后台图搜：搜到确定的角色名、且和刚才说的不一样，就补一句更正

        实测这条链路上 image_search 要 35~200 秒（偶发超时），所以只能放后台：
        先按视觉识别结果正常回复，搜到了再补一句，没搜到就什么都不说。
        """
        try:
            raw = await asyncio.to_thread(_fetch_image_bytes, image_url or "", image_path or "")
            if not raw:
                LOG.info("[图搜] 取图失败，跳过补正")
                return
            base_url = str(self.get_config("deepseek_base_url") or "").strip()
            api_key = str(self.get_config("deepseek_api_key") or "").strip()
            if not (base_url and api_key):
                return
            timeout = float(self.get_config("image_identify_search_timeout") or 240)
            keep = int(self.get_config("image_identify_search_results") or 0)
            LOG.info("[图搜] 后台开搜（超时 %.0fs，结果保留 %s）", timeout,
                     f"前 {keep} 条" if keep else "全部")
            res = await _ai(image_search_lookup, raw, base_url, api_key,
                            DEFAULT_CHAT_MODEL, 512, timeout, keep)
            if not res or not res.get("results"):
                LOG.info("[图搜] 没搜到相似图%s", f"（{res.get('error')}）" if res and res.get("error") else "")
                return
            meta = await _ai(_infer_name_from_search, str(res.get("answer") or ""),
                             [r.get("title", "") for r in res["results"]], base_url, api_key)
            if not meta or meta.get("confident") != "true" or not meta.get("name"):
                LOG.info("[图搜] 搜到了 %d 条相似图，但抽不出确定的角色名", len(res["results"]))
                return
            name = str(meta.get("name") or "").strip()
            work = str(meta.get("work") or "").strip()

            def _plain(s: str) -> str:
                s = re.sub(r"[（(].*?[)）]", "", str(s or ""))
                return re.sub(r"[\s\-—·、,，。.]", "", s).lower()

            if _plain(name) and _plain(name) in _plain(seen_fact):
                LOG.info("[图搜] 结论和刚才一致（%s），不用补话", name)
                return
            LOG.info("[图搜] 补正：%s（%s）↔ 刚才说的是 %s", name, work or "未注明",
                     seen_fact or "没认出来")
            prompt = (
                f"（刚才有人发图问这是谁，你说是「{seen_fact or '没认出来'}」，"
                f"后来你拿图去网上搜了相似图，确认是：{name}"
                + (f"（{work}）" if work else "")
                + "。用一两句话随口补一句更正，像群里接话那样，别解释你怎么搜的，"
                  "别分点，结尾带“喵~”）"
            )
            line = ""
            try:
                line = await _ai(darling_chat_text, prompt=prompt, base_url=base_url,
                                 api_key=api_key, enable_web_search=False,
                                 thinking=False, max_output_tokens=160)
            except Exception as exc:  # noqa: BLE001
                LOG.info("[图搜] 改写补正话术失败（%s）", str(exc)[:100])
            line = (str(line or "").strip()
                    or f"喵喵又去搜了一下这张图，应该是{name}"
                       + (f"（{work}）" if work else "") + "喵~")
            line = extract_after_think_tag(line) or line
            if "喵~" not in line:
                line = line.rstrip() + "喵~"
            await self._send_text_messages(event, line, is_group=is_group)
            LOG.info("[图搜] 补正已发出")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.info("[图搜] 补正任务异常（%s）", str(exc)[:160])

    def _link_char_budget(self, model_id: str, hard: bool = False) -> int:
        """每个链接正文的字数预算：困难任务 6000 字，其余 1200 字"""
        model = (model_id or "").lower()
        is_pro = hard or ("pro" in model)
        default = 6000 if is_pro else 1200
        key = "link_read_pro_chars" if is_pro else "link_read_lite_chars"
        try:
            value = int(self.get_config(key) or default)
        except Exception:
            value = default
        return max(200, min(value, 12000))

    def _link_context(self, prompt: str, model_id: str = "", hard: bool = False) -> str:
        """用户消息里有链接时，把正文抓下来垫到 prompt 后面

        本地抓（快、免费）优先；本地判定不合格（JS 页/需登录/导航壳子/PDF）
        再走千问 web_extractor 兜底（慢，但能读）。
        """
        if not self.get_config("link_read_enabled"):
            return prompt
        try:
            limit = int(self.get_config("link_read_max_links") or 2)
        except Exception:
            limit = 2
        links = extract_links(prompt, limit=max(1, min(limit, 5)))
        if not links:
            return prompt
        budget = self._link_char_budget(model_id or DEFAULT_CHAT_MODEL, hard=hard)
        per_link = max(300, budget // len(links))
        try:
            timeout = float(self.get_config("link_read_timeout") or 10)
        except Exception:
            timeout = 10.0
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        chunks: List[str] = []
        got = 0
        fallback = 0
        for link in links:
            page = fetch_link_page(link, max_chars=per_link, timeout=timeout)
            if page.get("ok"):
                got += 1
                chunks.append(f"<{link}>\n{page['text']}")
                continue
            # 本地不合格 → 工具兜底
            digest = ""
            if api_key and self.get_config("link_read_tool_fallback", True):
                LOG.info("[链接] 本地不合格（%s），改用 web_extractor 兜底: %s",
                         page.get("reason") or "unknown", link)
                digest = web_extract_digest(
                    link, base_url=base_url, api_key=api_key,
                    model_id=model_id or DEFAULT_CHAT_MODEL,
                    timeout=float(self.get_config("link_read_tool_timeout") or 120),
                    max_chars=per_link,
                )
            if digest:
                fallback += 1
                chunks.append(f"<{link}>\n{digest}")
            else:
                chunks.append(
                    f"<{link}>\n（喵喵本地没抓到正文（{page.get('reason') or 'unknown'}），"
                    "工具也没读出来，可能需要登录/是纯视频或图片/要 JS 渲染）"
                )
        LOG.info("[链接] 抓取完成 本地 %d 条 / 兜底 %d 条 / 共 %d 条，每条约 %d 字预算（模型 %s）",
                 got, fallback, len(links), per_link, model_id or DEFAULT_CHAT_MODEL)
        block = (
            "\n\n【用户分享的链接正文（喵喵抓的，可能被截断）】"
            "用户问的就是这些链接的内容时，直接依据下面正文回答，不要再凭记忆编，"
            "也不要再说自己打不开；正文里确实没写的部分，再老实说没看到喵~。\n"
            + "\n\n".join(chunks)
        )
        return prompt + block

    def _slang_context(self, prompt: str) -> str:
        """整条消息是个看不懂的拼音缩写/黑话时，先查出圈内语境与配套黑话垫进去

        把"查梗（开思考联网）"和"接话（关思考条件反射）"拆开：
        这里只注入圈内语境和配套接梗词，主回复就能关掉思考秒回，
        不会在思考链里推导出"XX是吧"这种答题腔。
        """
        if not self.get_config("slang_search_enabled", True):
            return prompt
        token = extract_slang_token(prompt)
        if not token:
            return prompt
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        if not base_url or not api_key:
            return prompt
        try:
            timeout = float(self.get_config("slang_search_timeout") or 45)
        except Exception:
            timeout = 45.0
        brief = web_search_slang_brief(
            token, base_url=base_url, api_key=api_key, timeout=timeout,
        )
        if not brief:
            return prompt
        block = (
            f"\n\n【内部暗语提示（{token}）｜只作背景，别把字面意思翻译出来】\n"
            f"{brief}\n"
            "回复时你已经是圈内老熟人：优先用上面列出的配套接梗/黑话缩写，或两三个词的组合连招、反问；"
            "没有就顺着语境吐槽一句。短一点，把词当自己会说的话用。"
        )
        return prompt + block

    def _slang_reply_table_path(self) -> str:
        """本地埋梗表路径；配置留空时用插件的 data/slang_replies.json"""
        raw = str(self.get_config("slang_reply_table_path") or "").strip()
        if raw:
            return raw
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "slang_replies.json")

    def _load_slang_reply_table(self) -> Dict[str, List[str]]:
        """读取「触发词 -> 参考接法」表，支持字符串或字符串列表，按文件 mtime 缓存"""
        path = self._slang_reply_table_path()
        try:
            st = os.stat(path)
            cache = getattr(self, "_slang_reply_cache", None)
            if cache and cache[0] == path and cache[1] == st.st_mtime_ns:
                return cache[2]
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            table: Dict[str, List[str]] = {}
            if isinstance(raw, dict):
                for k, v in raw.items():
                    key = str(k).strip()
                    if not key:
                        continue
                    if isinstance(v, str):
                        vals = [v.strip()] if v.strip() else []
                    elif isinstance(v, list):
                        vals = [str(x).strip() for x in v if str(x).strip()]
                    else:
                        continue
                    if vals:
                        table[key] = vals
            self._slang_reply_cache = (path, st.st_mtime_ns, table)
            return table
        except FileNotFoundError:
            self._slang_reply_cache = (path, -1, {})
            return {}
        except Exception as e:
            LOG.warning("[梗表] 读取失败 %s: %s", path, e)
            return {}

    def _slang_reply_context(self, prompt: str, filled: str) -> str:
        """用户消息命中本地埋梗表时，把表里的接法作为参考垫进 prompt"""
        if not self.get_config("slang_reply_enabled", True):
            return filled
        table = self._load_slang_reply_table()
        if not table:
            return filled

        def norm(s: str) -> str:
            return re.sub(r"\s+", "", (s or "").strip().lower()).replace("～", "~")

        msg = norm(prompt)
        if not msg:
            return filled
        hits = []
        for key, replies in table.items():
            nk = norm(key)
            if not nk:
                continue
            if re.fullmatch(r"[a-z0-9]+", nk):
                matched = re.search(r"(?<![a-z0-9])" + re.escape(nk) + r"(?![a-z0-9])", msg)
            else:
                matched = nk in msg
            if matched:
                hits.append((key, replies))
        if not hits:
            return filled
        hits.sort(key=lambda x: len(x[0]), reverse=True)
        lines = []
        for key, replies in hits[:5]:
            choices = " / ".join(f"「{r}」" for r in replies[:3])
            lines.append(f"「{key}」→ {choices}")
        block = (
            "\n\n【梗表参考｜对上了就直接顺着接，别解释这是表】\n"
            + "\n".join(lines)
            + "\n回复时挑一个参考接法，短一点，像群友顺手接梗；不要原样复读触发词，也不用硬凑。"
        )
        LOG.info("[梗表] 命中 %d 条：%s", len(hits), "、".join(k for k, _ in hits[:5]))
        return filled + block

    async def _prepare_reply(self, prompt: str) -> Any:
        """返回 (补好链接正文的 prompt, 给 AI 函数的 kwargs)

        困难任务判定用原始消息，避免抓来的长正文把"长度≥120"的判据顶高。
        抓网页是阻塞 IO，丢到线程池，别卡住事件循环（其它群还要用）。
        """
        kwargs = await self._reply_ai_kwargs_checked(prompt)
        # 注意：链接抓取只看用户原本发的内容。接梗检索的结果里会带"来源"链接，
        # 那些是模型自己给的参考，不该被当成用户分享的链接去抓（曾经白跑 48 秒）。
        filled = prompt
        if self.get_config("link_read_enabled") and extract_links(prompt, limit=1):
            filled = await asyncio.to_thread(self._link_context, prompt,
                                             kwargs.get("model_id", ""), bool(kwargs))
        # 接梗：整条消息就是个看不懂的缩写时，先查出圈内语境与配套黑话（带 24h 内存缓存），
        # 主回复直接关思考秒回。
        if self.get_config("slang_search_deterministic", True) and extract_slang_token(prompt):
            slang_filled = await asyncio.to_thread(self._slang_context, filled)
            if slang_filled != filled and not kwargs:
                kwargs["thinking"] = False
            filled = slang_filled
        filled = self._slang_reply_context(prompt, filled)
        return filled, kwargs

    def _recent_history_for_judge(self, group_id) -> str:
        """取最近的群聊记录（给"该不该开口"判断提供上下文）"""
        try:
            history = self._get_history(group_id)
        except Exception:
            return ""
        return (history or "")[-1500:]

    _USER_RECENT_MAX = 8

    def _note_user_text(self, group_id, user_id, text: str) -> None:
        """记下这个用户刚说的话，方便之后他发图时知道他在聊什么"""
        text = (text or "").strip()
        if not text:
            return
        key = f"{group_id}:{user_id}"
        bucket = self._user_recent.setdefault(key, [])
        bucket.append((time.time(), text[:200]))
        if len(bucket) > self._USER_RECENT_MAX:
            del bucket[:-self._USER_RECENT_MAX]

    def _recent_user_context(self, group_id, user_id, window: float = 900.0,
                             limit: int = 3) -> str:
        """取这个用户最近几句（默认 15 分钟内、最多 3 句）"""
        bucket = self._user_recent.get(f"{group_id}:{user_id}") or []
        now = time.time()
        texts = [t for ts, t in bucket if now - ts <= window and t]
        if not texts:
            return ""
        return " / ".join(texts[-limit:])

    # ----------------------------------------------------------
    # 纯图片暂存 / 复读
    # ----------------------------------------------------------

    def _stash_pending_image(self, gid: str, uid: str, name: str, images: list,
                             describe: bool = True) -> int:
        """把"只发了图、没配字"的消息先收着，返回这批一共攒了几张。

        攒着的图不会立刻触发回复；等下一条消息来了由 `_take_pending_image` 取走，
        处理时标注"这是上一条 XX 发的图"，这样同一个人连发两张、或者发完图再说一句，
        都只回一次。

        `describe=True` 时才会在后台把图描述一遍（`_describe_pending_images`）：
        描述存进 `_img_desc_cache` 并回填到聊天历史——这样积压的图不会只剩一个
        "[图片]"，模型也不会只知道第一张。**限制模式的群里默认不描述**（那里
        只认 @ / 喵喵开头 / 活跃名单 / 表情包关键词 / 复读，攒的图不该偷偷花视觉调用）。
        """
        images = [img for img in (images or []) if img is not None]
        if not images:
            return 0
        now = time.time()
        ttl = float(self.get_config("pending_image_ttl") or 120)
        max_n = max(1, int(self.get_config("pending_image_max") or 3))
        cur = self._pending_image.get(gid)
        if not isinstance(cur, dict) or now - float(cur.get("time") or 0) > ttl:
            cur = {"user_id": uid, "name": name, "images": [], "time": now}
        cur["user_id"] = uid
        cur["name"] = name or str(uid)
        cur["time"] = now
        cur["images"] = (list(cur.get("images") or []) + images)[-max_n:]
        self._pending_image[gid] = cur
        if describe:
            self._schedule_pending_describe(gid, str(cur["name"]))
        return len(cur["images"])

    def _schedule_pending_describe(self, gid: str, name: str):
        """给攒着的图起一个后台描述任务（同一个群同时只跑一个）"""
        if not bool(self.get_config("pending_image_describe", True)):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 没有运行中的事件循环（单测/关闭阶段）就跳过，不影响主流程
            return
        task = self._pending_desc_tasks.get(gid)
        if task is not None and not task.done():
            # 已有任务在跑：等它结束时再补一轮，别把新加的图漏掉
            item = self._pending_image.get(gid)
            if isinstance(item, dict):
                item["desc_dirty"] = True
            return
        self._pending_desc_tasks[gid] = loop.create_task(
            self._describe_pending_images(gid, name)
        )

    async def _describe_pending_images(self, gid: str, name: str = ""):
        """后台把攒着的图描述一遍，存进缓存并回填聊天历史。

        图片描述只写一句话（512px、关思考），比正经看图便宜得多；
        目的有二：① 连发多张时模型也能知道后面几张是什么
        ② 历史里不再是清一色的 "[图片]"。
        """
        item = self._pending_image.get(gid)
        if not isinstance(item, dict):
            return
        images = list(item.get("images") or [])
        if not images:
            return
        max_n = max(1, int(self.get_config("pending_image_describe_max") or 3))
        targets = images[-max_n:]
        sem = asyncio.Semaphore(2)
        owner = str(item.get("name") or name or item.get("user_id") or "")

        async def one(seg):
            key = self._img_desc_key(seg)
            if not key or key in self._img_desc_cache:
                return None
            async with sem:
                url = self._seg_field(seg, "url", "") or ""
                f = self._seg_field(seg, "file", "") or ""
                if not url and not f:
                    return None
                try:
                    desc = await self._describe_image(url, f)
                except Exception as e:
                    LOG.warning("[图片暂存] 描述失败: %s", e)
                    return None
            text = self._desc_text(desc)
            if text:
                self._img_desc_cache[key] = text
                self._trim_img_desc_cache()
            return text

        texts = [t for t in await asyncio.gather(*[one(s) for s in targets]) if t]
        if texts:
            LOG.info("[图片暂存] 群 %s 后台描述完成 %d 张：%s", gid, len(texts), "；".join(texts)[:120])
            self._patch_last_history_image(gid, owner, texts)
        # 这轮跑着的时候又攒了新图 → 补一轮（缓存命中的会直接跳过）
        cur = self._pending_image.get(gid)
        if isinstance(cur, dict) and cur.pop("desc_dirty", False):
            self._pending_desc_tasks.pop(gid, None)
            self._schedule_pending_describe(gid, str(cur.get("name") or owner))

    @staticmethod
    def _desc_text(desc: str) -> str:
        """把 "[图片:xxx]" 还原成纯描述，失败/空返回空串"""
        text = str(desc or "").strip()
        if not text or text == "[图片]":
            return ""
        if text.startswith("[图片:") and text.endswith("]"):
            text = text[len("[图片:"):-1].strip()
        return text

    def _img_desc_key(self, seg) -> str:
        """图片描述缓存的键：优先 url，其次 file"""
        url = str(self._seg_field(seg, "url", "") or "")
        if url:
            return url
        return str(self._seg_field(seg, "file", "") or "")

    def _trim_img_desc_cache(self):
        limit = 200
        while len(self._img_desc_cache) > limit:
            try:
                self._img_desc_cache.pop(next(iter(self._img_desc_cache)))
            except StopIteration:
                break

    def _patch_last_history_image(self, gid: str, name: str, texts: list):
        """把历史里最后那条 "[图片]" 补成 "[图片:描述]"

        只在这个群的历史确实以 `\\n{name}：[图片]` 结尾时才改，避免串到别人的消息上。
        """
        desc = "；".join(t for t in texts if t)
        if not desc or not name:
            return
        hist = (self.data.get("chat_history") or {}).get(str(gid))
        if not isinstance(hist, str) or not hist:
            return
        old = f"\n{name}：[图片]"
        if not hist.endswith(old):
            return
        self.data["chat_history"][str(gid)] = hist[: -len(old)] + f"\n{name}：[图片:{desc}]"

    def _pending_image_descs(self, images: list) -> list:
        """取攒着图的描述（没描述过的返回空串），与 images 一一对应"""
        out = []
        for seg in (images or []):
            key = self._img_desc_key(seg)
            out.append(self._img_desc_cache.get(key, "") if key else "")
        return out

    def _take_pending_image(self, gid: str):
        """取走这个群攒着的图（过期就丢掉）。没有则返回 None。"""
        item = self._pending_image.pop(gid, None)
        if not isinstance(item, dict):
            return None
        ttl = float(self.get_config("pending_image_ttl") or 120)
        if time.time() - float(item.get("time") or 0) > ttl:
            LOG.info("[图片暂存] 群 %s 的图超过 %.0f 秒没人接着说，丢掉", gid, ttl)
            return None
        if not item.get("images"):
            return None
        return item

    def _try_repeat(self, gid: str, uid: str, bot_id: str, text: str) -> bool:
        """两个不同的人连着发同一条纯文本 → 复读一遍。返回 True 表示已经复读。

        这里只负责记账和判断，真正发送由调用方做，方便不同入口共用。
        注意：自己发的消息、太长/太短的消息、带图消息都不参与。
        """
        if not bool(self.get_config("repeat_enabled", True)):
            return False
        if not bot_id or str(uid) == str(bot_id):
            return False
        body = (text or "").strip()
        # 空消息（纯图/纯表情）和超长消息（公告、粘贴的日志）不参与复读
        if not body or len(body) > 80:
            return False
        prev = self.last_user_msg_text.get(gid)
        if (isinstance(prev, dict) and prev.get("text") == body
                and str(prev.get("uid")) != str(uid)):
            cooldown = float(self.get_config("repeat_cooldown") or 5)
            now = time.time()
            if now - self.last_repeat_time.get(gid, 0) >= cooldown:
                self.last_repeat_time[gid] = now
                # 复读后清空记录，防止连环复读同一条
                self.last_user_msg_text[gid] = None
                return True
        self.last_user_msg_text[gid] = {"text": body, "uid": str(uid)}
        return False

    # ----------------------------------------------------------
    # 群消息处理
    # ----------------------------------------------------------

    @registrar.qq.on_group_message()
    async def on_group_message(self, event: GroupMessageEvent):
        self._remember_message(event)
        raw = event.raw_message or ""
        plain_text = event.message.text or ""
        # QQ 分享的链接卡片是 json/xml 段，message.text 里没有 →
        # 把卡片里真正的链接补进文本，否则发链接它根本看不见
        _card_links0 = extract_links(raw)
        if _card_links0 and not any(u in plain_text for u in _card_links0):
            plain_text = (plain_text + " " + " ".join(_card_links0)).strip()
        bot_id = str(event.self_id)
        gid = str(event.group_id)
        uid = str(event.user_id)

        # --- 纯图片消息：先攒着，等一下条消息再"连图带话"一起看 ---
        # 必须放在最前面（尤其要在"给图片写描述"之前）：写描述要先调一次视觉模型，
        # 得 2~4 秒，群里紧跟着的那句"这是谁"会赶在暂存之前到达，于是拿不到这张图
        # （2026-11-20 实测踩过：图被吃掉、问题只能拿空图回答）。
        _early_at = event.message.is_at(event.self_id)
        _early_has_img = any(
            self._seg_type(seg) == 'image'
            for seg in event.message
        )
        _early_quote = any(
            self._seg_type(seg) == 'reply'
            for seg in event.message
        )
        if (_early_has_img and not plain_text.strip() and not _early_quote
                and not _early_at and not plain_text.strip().startswith("喵喵")):
            _sender = getattr(event.sender, 'nickname', '') or uid
            # 只有「解除限制的群」或「这个用户此刻在活跃名单里」才值得花钱描述图片；
            # 限制模式里光发图的人既不会被回话，也不该白白消耗视觉调用。
            _early_active = ((gid, uid) in self.active_sessions
                             and self.active_sessions[(gid, uid)] > time.time())
            _early_describe = bool(self._is_unlimited(gid) or _early_active)
            _n = self._stash_pending_image(
                gid, uid, _sender, list(event.message.filter(Image)),
                describe=_early_describe,
            )
            self.last_group_msg[gid] = {
                "user_id": uid, "name": _sender, "text": "",
                "content": "[图片]", "time": time.time()
            }
            self._add_to_history(event.group_id, event.user_id, _sender, "[图片]")
            LOG.info("[图片暂存] 群 %s %s 只发了图片，先攒着（共 %d 张），等下一句一起看",
                     gid, _sender, _n)
            return

        # 群成员描述（供 AI @群友使用），惰性获取并缓存
        members_desc = await self._get_group_members_desc(gid)

        # 检查上一条消息（用于拼接）：同一用户、30秒内
        last_msg = self.last_group_msg.get(gid, {})
        should_concat = (
            bool(last_msg) and
            str(last_msg.get("user_id", "")) == uid and
            (time.time() - last_msg.get("time", 0) < 30)
        )
        concat_text = last_msg.get("text", "") if should_concat else ""

        # --- 保存所有群消息到历史记录（格式：昵称:内容）---
        sender_name = getattr(event.sender, 'nickname', '') or str(event.user_id)
        # 限制模式的群里，只有白名单（@ / 喵喵开头 / 活跃名单）才值得花钱识别图片写历史；
        # 不然没被叫的群里每张图都会白花一次视觉调用。
        _hist_at = event.message.is_at(event.self_id)
        _hist_mm = plain_text.strip().startswith("喵喵")
        _hist_active = ((gid, uid) in self.active_sessions
                        and self.active_sessions[(gid, uid)] > time.time())
        _hist_vision = bool(self._is_unlimited(gid) or _hist_at or _hist_mm or _hist_active)
        readable_content = await self._message_to_readable(event, describe_images=_hist_vision)

        # 更新最后一条消息为当前消息
        self.last_group_msg[gid] = {
            "user_id": uid,
            "name": sender_name,
            "text": plain_text,
            "content": readable_content,
            "time": time.time()
        }

        self._add_to_history(event.group_id, event.user_id, sender_name, readable_content)

        # --- 命令：查看聊天记录 ---
        if plain_text.strip() == "查看聊天记录":
            history = self._get_history(event.group_id)
            await event.reply(text=history if history else "（歪头）喵喵还没有聊天记录喵~")
            return

        # --- 命令：喵喵失忆 ---
        if plain_text.strip() == "喵喵失忆":
            self._clear_history(event.group_id)
            await event.reply(text="喵喵好像忘记了什么了喵~")
            return

        # --- 命令：喵喵p图 ---
        if plain_text.startswith("喵喵p图 "):
            keyword = plain_text[5:].strip()
            if not keyword:
                await event.reply(text="（歪头）主人要搜什么图片呀喵~ 格式：喵喵p图 关键词")
                return
            await event.reply(text="（摇尾巴）喵喵正在找图片喵~")
            pic_url = await _ai(get_luoli_picture, keyword)
            if pic_url:
                await self._send_image(event, pic_url)
            else:
                await event.reply(text="（蹭蹭主人）没有找到相关图片喵~ 换个关键词试试吧喵~")
            return

        # --- 命令：喵喵gal ---
        if plain_text.strip() == "喵喵gal":
            pic_url = random_galgame_pic()
            await self._send_image(event, pic_url)
            return

        # --- 命令：/活跃名单 @用户 秒数（延长活跃时间）---
        if plain_text.strip().startswith("/活跃名单 "):
            # 提取@的用户
            at_users = []
            for seg in event.message:
                seg_type = self._seg_type(seg)
                if seg_type == 'at':
                    at_uid = getattr(seg, 'user_id', None) or getattr(seg, 'qq', None)
                    if at_uid:
                        at_users.append(str(at_uid))
            # 提取时间参数（最后的数字）
            time_match = re.search(r'(\d+)\s*$', plain_text.strip())
            seconds = int(time_match.group(1)) if time_match else 0
            if not at_users or seconds <= 0:
                await event.reply(text="格式：/活跃名单 @用户 秒数喵~")
                return
            target_uid = at_users[0]
            current_time = time.time()
            # 在原有剩余时间基础上增加秒数（按群区分：只影响当前群）
            active_key = (gid, target_uid)
            existing = self.active_sessions.get(active_key, current_time)
            self.active_sessions[active_key] = max(existing, current_time) + seconds
            await event.reply(text=f"已为用户延长 {seconds} 秒活跃时间喵~")
            return

        # --- 命令：/清空活跃 @用户（清空活跃时间）---
        if plain_text.strip().startswith("/清空活跃 "):
            at_users = []
            for seg in event.message:
                seg_type = self._seg_type(seg)
                if seg_type == 'at':
                    at_uid = getattr(seg, 'user_id', None) or getattr(seg, 'qq', None)
                    if at_uid:
                        at_users.append(str(at_uid))
            if not at_users:
                await event.reply(text="格式：/清空活跃 @用户喵~")
                return
            target_uid = at_users[0]
            removed = self.active_sessions.pop((gid, target_uid), None)
            if removed is not None:
                await event.reply(text="已清空该用户的活跃时间喵~")
            else:
                await event.reply(text="该用户不在活跃名单中喵~")
            return

        # --- 代码运行功能（优先处理）---
        if await self._try_code_run(event, plain_text, uid, is_group=True):
            return

        # --- 命令：查询解除限制模式状态（任何人可查，方便重启后确认设置还在）---
        if self._match_unlimited_status(plain_text):
            state = "已开启" if self._is_unlimited(gid) else "未开启"
            await self._send_text_messages(
                event,
                f"本群解除限制模式{state}喵~（以 unlimited_control.yaml 为准，重启后保留）"
            )
            return

        # --- 命令：开启/关闭解除限制模式（开启后本群所有消息都由喵喵自主判断是否回复）---
        unlimited_cmd = self._match_unlimited_command(plain_text)
        if unlimited_cmd is not None:
            if not self._can_toggle_unlimited(event):
                await self._send_text_messages(event, "只有主人和群管理员才能开关解除限制模式喵~")
                return
            self._set_unlimited(gid, unlimited_cmd, uid)
            if unlimited_cmd:
                await self._send_text_messages(
                    event,
                    "解除限制模式已开启喵~ 这个群接下来的消息喵喵会自己判断要不要接话喵~（已写进 unlimited_control.yaml，重启后仍然有效）"
                )
            else:
                await self._send_text_messages(event, "解除限制模式已关闭喵~ 喵喵又变回乖孩子了喵~（已写进 unlimited_control.yaml）")
            return

        # --- 判断是否触发 AI 聊天 ---
        is_at_bot = event.message.is_at(event.self_id)
        starts_with_mm = plain_text.strip().startswith("喵喵")
        starts_with_mmm = plain_text.strip().startswith("喵喵喵")
        # 解除限制模式：本群所有消息都进入 AI 自主判断，不再要求 @ / 喵喵前缀 / 活跃期
        unlimited_mode = self._is_unlimited(gid)
        # 本条消息是否带图：解除限制模式下"只发一张图"也要能进看图分支，
        # 不能被"要不要接话"的文本判定拦掉（判定模型看不到图，只会当空消息忽略）
        message_has_image = any(
            (getattr(seg, "_type", None) or getattr(seg, "type", None)) == "image"
            for seg in event.message
        )

        # 检查用户是否在活跃会话期内（30秒内曾与bot交互，无需再次@；按群区分）
        user_id = str(event.user_id)
        current_time = time.time()
        is_user_active = ((gid, user_id) in self.active_sessions and
                          self.active_sessions[(gid, user_id)] > current_time)

        # 隔壁插件的指令（翻唱 / 清唱 …）交给它自己回；除非主人在叫喵喵
        if (not (is_at_bot or starts_with_mm or starts_with_mmm or is_user_active)
                and _is_sibling_command(plain_text)):
            return

        # --- 整活：被 @ 且内容正好是「你是谁」→ 背一遍原神风格开场白（群名按本群填） ---
        # 必须「被 @」且整句就是这三个字，群里别人互相问"你是谁"不会触发。
        if is_at_bot and _is_who_are_you(plain_text):
            _gname = await self._group_name(gid)
            _egg = _who_are_you_reply(_gname)
            LOG.info("[整活] 群 %s（%s）有人问「你是谁」，回了开场白", gid, _gname or "群名未知")
            await self.api.qq.messaging.send_group_msg(
                gid, [{"type": "text", "data": {"text": _egg}}]
            )
            self._add_to_history(gid, "", "喵喵", _egg, is_bot=True)
            return

        # --- 复读功能：两个不同的人连着发同一条纯文本 ---
        # 必须放在"要不要接话"之前判断：解除限制模式开着、或者对方刚好在活跃期，
        # 以前都会绕开复读代码，所以群里看起来"复读完全失效"。
        if not (is_at_bot or starts_with_mm or starts_with_mmm):
            if self._try_repeat(gid, uid, bot_id, plain_text):
                _repeat_text = plain_text.strip()
                if not _repeat_text.endswith(("喵~", "喵～", "喵∽", "喵∼")):
                    _repeat_text += "喵~"
                LOG.info("[复读] 群 %s 复读：%s", gid, _repeat_text[:40])
                await self.api.qq.messaging.send_group_msg(
                    gid, [{"type": "text", "data": {"text": _repeat_text}}]
                )
                return

        # --- 纯图片消息：先攒着，等下一条消息再"连图带话"一起看 ---
        # 只发图、没配字、没引用、也没明确叫喵喵 → 现在不回复，否则群里每张图
        # 都要被回一句（这是"回复频率太高"的主要来源）。
        _has_quote_seg = any(
            self._seg_type(seg) == 'reply'
            for seg in event.message
        )
        if (message_has_image and not plain_text.strip() and not _has_quote_seg
                and not (is_at_bot or starts_with_mm or starts_with_mmm)):
            # 兜底：正常情况下这种消息在上面"纯图片先攒着"那一段就 return 了，
            # 这里只防以后有人把那段挪走。
            _fb_active = ((gid, uid) in self.active_sessions
                          and self.active_sessions[(gid, uid)] > time.time())
            _n = self._stash_pending_image(
                gid, uid, sender_name, list(event.message.filter(Image)),
                describe=bool(unlimited_mode or _fb_active),
            )
            LOG.info("[图片暂存] 群 %s %s 只发了图片，先攒着（共 %d 张），等下一句一起看",
                     gid, sender_name, _n)
            return

        # 限制模式的白名单（主人 2026-11-21 定）：只有①被 @ ②以「喵喵」开头
        # ③活跃名单里的用户 ④复读（上面的判断已处理）⑤表情包关键词（meme_maker 自己回）
        # 才允许接话。以前「发完图紧接着说话」也算触发，结果没被叫的人也会被回一句，
        # 现在这条已删掉——攒着的图只有在这几条白名单触发时才会被一起用上。
        if not (is_at_bot or starts_with_mm or starts_with_mmm or is_user_active
                or unlimited_mode):
            # 他上一条刚发过图、这句却没被叫到 —— 正是"没 @ 却自己冒出来"的老毛病，
            # 单独打一条 INFO，方便以后在日志里核对有没有漏网。
            _skip_pend = self._pending_image.get(gid)
            if isinstance(_skip_pend, dict) and str(_skip_pend.get("user_id")) == uid:
                LOG.info(
                    "[限制模式] 群 %s 的 %s 接着上一条的图说话，但没@也没在活跃期，这次不接",
                    gid, sender_name,
                )
            LOG.debug(
                "[限制模式] 群 %s 的这条消息不在白名单（无@/无喵喵前缀/非活跃/非解除限制），不接",
                gid,
            )
            return

        # 活跃期内如果用户 @ 了别人（不是 @ bot），说明在开展另一个话题，移除活跃名单
        if is_user_active and not is_at_bot:
            has_at_other = False
            for seg in event.message:
                seg_type = self._seg_type(seg)
                if seg_type == 'at':
                    at_uid = getattr(seg, 'user_id', None) or getattr(seg, 'qq', None)
                    if at_uid and str(at_uid) != str(event.self_id):
                        has_at_other = True
                        break
            if has_at_other:
                self.active_sessions.pop((gid, user_id), None)
                return

        # --- 活跃期消息合并（防抖窗口）：用户常把一句话拆成多条消息 ---
        # 活跃期内、无@、无喵喵前缀、有文字的普通消息 → 进入合并缓冲，
        # 窗口内同用户继续发消息则合并，窗口结束由 LLM 自主判断是否回复。
        # @bot / 喵喵前缀 / 带图消息 仍走即时回复，不受影响。
        if is_user_active and not is_at_bot and not starts_with_mm and not starts_with_mmm:
            has_image = any(
                self._seg_type(seg) == 'image'
                for seg in event.message
            )
            if plain_text.strip() and not has_image:
                await self._buffer_group_msg(gid, uid, plain_text)
                return

        # --- 发言间隔：同一群里两次"主动发言"至少隔 reply_min_gap 秒 ---
        # 被 @ / 叫"喵喵" 属于明确找它，不守这 15 秒；但同一波连发（3 秒内）只回一次。
        # 关键：先占名额再干活。原来只看"上次真正发出去的时间"，
        # 两条消息几乎同时到达时两边都还没发过话，于是都通过检查各回一条（刷屏 bug）。
        if not (is_at_bot or starts_with_mm or starts_with_mmm):
            _slot = self._reserve_speak_slot(gid)
            if not _slot:
                _kind, _left = self._speak_block_info(gid)
                if _kind == "inflight":
                    LOG.info("[发言间隔] 群 %s 上一条还在处理（独占窗口还要 %.1f 秒），这条先不接 | %s",
                             gid, _left, (plain_text or "")[:30])
                else:
                    LOG.info("[发言间隔] 群 %s 距上次发言还有 %.1f 秒（要求 %s 秒），这条先不接 | %s",
                             gid, _left, self.get_config("reply_min_gap"), (plain_text or "")[:30])
                return
        else:
            _slot = self._reserve_speak_slot(gid, at_request=True)
            if not _slot:
                LOG.info("[发言间隔] 群 %s 这一波已经回过了，这条不再单独回 | %s",
                         gid, (plain_text or "")[:40])
                return

        # --- 黑名单检查 ---
        bad_id = str(self.get_config("bad_id") or "")
        if bad_id and str(event.user_id) == bad_id:
            await event.reply(text="喵喵不想理你喵~")
            self._release_speak_slot(gid, _slot)
            return

        # --- 获取配置 ---
        base_url = str(self.get_config("deepseek_base_url") or "")
        api_key = str(self.get_config("deepseek_api_key") or "")
        if not base_url or not api_key:
            await event.reply(text="（蹭蹭主人）喵喵还没有配置 API 哦喵~ 请先在插件配置中设置 deepseek_base_url 和 deepseek_api_key")
            self._release_speak_slot(gid, _slot)
            return

        # --- 获取引用消息 ---
        (
            quoted_text,
            quoted_image_url,
            quoted_image_file,
            quoted_image_path,
        ) = await self._get_quoted_message(event)

        # --- 清洗当前消息文本 ---
        # 先将@段替换为@群昵称，让大模型更容易理解
        raw = await self._replace_at_with_nickname(raw, event)
        user_clean = clean_cq_codes(raw)

        # QQ 分享的链接卡片（json/xml 段）会被 clean_cq_codes 整段吃掉，
        # 这里把卡片里真正的链接补回文本，模型才看得到、才能去搜/去读。
        _card_links = extract_links(raw)
        if _card_links and not any(u in user_clean for u in _card_links):
            user_clean = (user_clean + "\n" +
                          "\n".join(_card_links)).strip()

        # --- 上一条纯图片：连图带话一起看 ---
        # 之前有人只发了图（没配字），现在这条是"跟进"消息：把图接上来，
        # 并在提示里标明"图是上一条 XX 发的"，不然模型会以为是当前说话的人发的。
        # 上一条攒的图只有"本人接着说"或者"有人明确叫喵喵"时才接过来，
        # 免得别人一句闲聊就把图抢走（抢走之后发图的人再问就没图了）。
        _pend_head = self._pending_image.get(gid)
        _pend_mine = (isinstance(_pend_head, dict)
                      and str(_pend_head.get("user_id")) == uid)
        pending_img = None
        if _pend_mine or is_at_bot or starts_with_mm or starts_with_mmm:
            pending_img = self._take_pending_image(gid)
        pending_images = list(pending_img.get("images") or []) if pending_img else []
        pending_descs = self._pending_image_descs(pending_images) if pending_images else []
        pending_note = ""
        if pending_img:
            _pname = pending_img.get("name") or pending_img.get("user_id") or "群友"
            _noun = "这几张图" if len(pending_images) > 1 else "这张图"
            pending_note = (f"（{_noun}是上一条消息里 {_pname} 发的，"
                            f"不是现在说话的 {sender_name} 发的）")
            LOG.info("[图片暂存] 群 %s 把上一条 %s 的 %d 张图接到 %s 这条消息上",
                     gid, _pname, len(pending_images), sender_name)
        # 攒着的时候后台已经描述过一部分，顺手喂给模型（多张图时它只看得见第一张）
        _known_descs = [d for d in pending_descs if d]
        pending_desc_hint = ""
        if _known_descs:
            pending_desc_hint = "（上一条的图，喵喵之前看到的是：" + "；".join(
                f"{i + 1}) {d}" for i, d in enumerate(pending_descs) if d
            ) + "）"

        # --- 构造输入 ---
        if quoted_text:
            if not user_clean:
                user_input = f"---引用的消息---\n{quoted_text}\n---引用结束---\n（用户没有附加其他消息）"
            else:
                user_input = f"---引用的消息---\n{quoted_text}\n---引用结束---\n{user_clean}"
        else:
            if user_clean:
                user_input = user_clean
            elif message_has_image:
                # 只发图片没配文字：别告诉模型"用户未输入有效文字"，否则它会答"你想说什么喵"
                user_input = "（用户发了一张图片）"
            else:
                user_input = "（用户未输入有效文字）"

        # 如果上一条消息是同一用户且在30秒内，且当前消息只有@没有实质内容（用户先提要求再@喵喵），拼接作为用户输入
        if concat_text and not quoted_text and not user_clean.strip():
            user_input = concat_text

        # 把"这是上一条 XX 发的图"标进输入，模型才知道图不是眼前这个人发的
        if pending_note:
            user_input = f"{pending_note}\n{user_input}" if user_input.strip() else pending_note

        # 记下这个用户说过的话（发图时要用作上下文）
        self._note_user_text(gid, user_id, user_clean or (user_input if not message_has_image else ""))

        # --- 检测图片 ---
        current_images = event.message.filter(Image)
        has_current_image = bool(current_images)
        has_quoted_image = bool(quoted_image_url or quoted_image_file or quoted_image_path)
        # 本条没带图、但上一条攒了图 → 这次要连上一条的图一起看
        has_pending_image = bool(pending_images) and not has_current_image and not has_quoted_image

        # --- 获取历史记录（长度由 _add_to_history 统一管：涨到 15k 才裁到 3k）---
        history_text = self._get_history(event.group_id)

        # --- 解除限制模式：由 AI 自主判断这条消息要不要接话 ---
        # 只在"被动触发"时判定（没@、没喵喵前缀、不在活跃期）；
        # @ / 喵喵前缀 / 活跃期 已经是明确在找喵喵，无需再判。
        # 图片消息也不判：判定模型看不到图，只会把"[图片]"判成不值得回复，
        # 导致"只发一张图"永远进不了视觉分支。
        passive_unlimited = self._unlimited_passive(
            unlimited_mode, is_at_bot, starts_with_mm, starts_with_mmm, is_user_active
        )
        # 本条带图、或者上一条攒了图 → 都算"有图要看"
        _image_context = bool(message_has_image or has_pending_image)
        # 纯图（没配字）只在"被点名"时才会走到这里，不需要判定；
        # 但"先发图、紧接着又说话"这种跟进句不再强制回复 —— 交回模型看情景判断：
        # 有时候他是接着图在跟你聊，有时候只是自己在群里感慨，硬回一句很出戏。
        _pending_follow = bool(has_pending_image and user_clean.strip())
        _pending_follow_judge = self._pending_follow_needs_judge(
            has_pending_image, bool(user_clean.strip()),
            is_at_bot, starts_with_mm, starts_with_mmm
        )
        if passive_unlimited and _image_context:
            LOG.info("[解除限制模式] 群 %s 收到%s图片，跳过接话判定直接看图", gid,
                     "上一条攒的" if has_pending_image else "")
        _unlimited_judge = self._unlimited_needs_judge(
            unlimited_mode, message_has_image, is_at_bot,
            starts_with_mm, starts_with_mmm, is_user_active
        )
        if _unlimited_judge or _pending_follow_judge:
            gid_str = str(gid)
            if time.time() - self._unlimited_last_reply.get(gid_str, 0) < 4:
                self._release_speak_slot(gid, _slot)
                return  # 刚回过话：冷却期内不再判定，避免连环刷屏
            if self._unlimited_pending.get(gid_str):
                self._release_speak_slot(gid, _slot)
                return  # 已有一次判定在进行，丢弃这条避免并发刷屏
            self._unlimited_pending[gid_str] = True
            try:
                if _pending_follow_judge:
                    # 把上一条的图（有描述就用描述）一起给判定模型，它才知道"这句话是不是在跟你聊图"
                    _desc = "；".join([d for d in pending_descs if d])[:120]
                    _pic = f"（先发了一张图{f'：{_desc}' if _desc else ''}）"
                    judge_prompt = f"{sender_name}：{_pic}接着说：{user_clean}"
                else:
                    judge_prompt = f"{sender_name}：{user_clean or ('[图片]' if _image_context else '[非文本消息]')}"
                should_reply = await _ai(
                    ai_judge_should_reply,
                    judge_prompt,
                    base_url,
                    api_key,
                    context=self._recent_history_for_judge(gid),
                    speech_counts=self._speech_counts(gid),
                    more_active=bool(self.get_config("unlimited_reply_more", True)),
                )
            except Exception as e:
                LOG.error(f"解除限制模式判断失败: {e}")
                should_reply = False
            finally:
                self._unlimited_pending.pop(gid_str, None)
            if not should_reply:
                if _pending_follow_judge:
                    LOG.info(f"群 {gid_str} 发图后跟进的一句，判定不值得回（图先留到下一条）| {user_clean[:40]}")
                else:
                    LOG.info(f"解除限制模式: 群 {gid_str} 不回复 | {user_clean[:40]}")
                self._release_speak_slot(gid, _slot)
                return
            LOG.info(f"解除限制模式: 群 {gid_str} 决定回复（模型判定）| {user_clean[:40]}")

        # --- 发言节奏：把"最近说了几次"喂给模型，让它自己决定要不要开口 ---
        _speech_hint = self._speech_budget_hint(gid) if unlimited_mode else ""
        if unlimited_mode and _speech_hint and self._looks_technical(user_clean):
            # 技术/排障话题：群里多半是几个人在互相排查，它插话只会显得刷屏
            _speech_hint += ("\n（这条消息偏技术/排障：报错、配置、代码、梯子之类。他们大概率在互相对答案，"
                             "你别抢答；实在有想吐槽的、或者他们卡住了，也可以接一句短的，别长篇大论）")
        # 表情包：告诉模型有哪些图可发、怎么发（extra_system 每次会变，不污染主提示词）
        _meme_hint = self._meme_hint()
        if _meme_hint and self._looks_like_question(user_clean):
            # 问句/求助必须给文字答案，别用一个表情包糊弄过去
            _meme_hint += "\n（这条是问句或求助：这次用文字正面回答，表情包留到下次。）"
        if _meme_hint:
            _speech_hint = (_speech_hint + "\n" + _meme_hint) if _speech_hint else _meme_hint
        if unlimited_mode and not (is_at_bot or starts_with_mm or starts_with_mmm) \
                and self._speech_hard_cap_hit(gid):
            LOG.info("[发言节奏] 群 %s 已超出硬上限（%s），这条不发", gid,
                     self._speech_counts(gid))
            self._release_speak_slot(gid, _slot)
            return

        # --- 图片识别 ---
        if "看图" in user_clean or has_current_image or has_quoted_image or has_pending_image:
            image_url = None
            image_path = None
            if has_current_image:
                # 多张图时看最后一张（最像"他现在想说的"），其余先不处理
                image_url = getattr(current_images[-1], 'url', None)
                cur_file = getattr(current_images[-1], 'file', None)
                # 当前图片也优先拿本地缓存路径（防止URL下载400）
                if cur_file:
                    image_path = await self._get_image_local_path(cur_file)
            elif has_pending_image:
                # 上一条攒下的图（这条消息是跟进的那句）
                # 多张时挑最新的一张给视觉模型看，更早的那几张靠后台描述兜住
                _pseg = pending_images[-1]
                image_url = self._seg_field(_pseg, "url")
                _pfile = self._seg_field(_pseg, "file")
                if _pfile:
                    image_path = await self._get_image_local_path(_pfile)
            if not image_url and has_quoted_image:
                image_url = quoted_image_url
                # 引用图片：优先用事件自带本地路径，再拿 get_image 兜底
                if quoted_image_path:
                    image_path = quoted_image_path
                elif quoted_image_file:
                    image_path = await self._get_image_local_path(quoted_image_file)

            # --- 带图 + 「帮我改成…」→ 图生图（seedream，关水印）---
            # 引用的图、本条直接发的一张/多张、上一条攒下的图都算（群里常见的几种说法）；
            # 配了话才判，光发图不判。判定命中就直接出图并回话，不再走下面的看图流程
            if user_clean.strip() and (has_quoted_image or has_current_image or has_pending_image):
                _ref_urls: List[str] = []
                _ref_paths: List[str] = []
                try:
                    _max_refs = int(self.get_config("image_edit_max_refs", 4) or 4)
                except Exception:
                    _max_refs = 4
                _max_refs = max(1, min(10, _max_refs))
                # 引用图要和新发的图一起当参考图（用户 m02043：以前只送出去了第二张）
                if has_quoted_image and (quoted_image_url or quoted_image_file or quoted_image_path):
                    _qu = quoted_image_url or ""
                    _qp = quoted_image_path or ""
                    if not _qp and quoted_image_file:
                        try:
                            _qp = await self._get_image_local_path(quoted_image_file) or ""
                        except Exception:
                            _qp = ""
                    if _qu or _qp:
                        _ref_urls.append(_qu)
                        _ref_paths.append(_qp)
                if has_current_image:
                    _segs = list(current_images)[-_max_refs:]
                elif has_pending_image:
                    _segs = list(pending_images)[-_max_refs:]
                else:
                    _segs = []
                for _seg in _segs:
                    _u = self._seg_field(_seg, "url") or ""
                    _f = self._seg_field(_seg, "file") or ""
                    _p = ""
                    if _f:
                        try:
                            _p = await self._get_image_local_path(_f) or ""
                        except Exception:
                            _p = ""
                    if _u or _p:
                        # 同一张图别重复计入（引用图有时和本条图是同一张）
                        if (_u and _u in _ref_urls) or (_p and _p in _ref_paths):
                            continue
                        _ref_urls.append(_u)
                        _ref_paths.append(_p)
                if not _ref_urls and not _ref_paths:
                    _ref_urls = [image_url or ""]
                    _ref_paths = [image_path or ""]
                if await self._try_image_edit(
                        event, gid, uid, sender_name, user_clean,
                        image_url=image_url or "",
                        image_path=image_path,
                        image_urls=_ref_urls,
                        image_paths=_ref_paths,
                        history_text=history_text, is_group=True):
                    self._release_speak_slot(gid, _slot)
                    return

            # --- 解除限制模式下的看图：信息量大 → 开深度思考；带上下文；不回"纯卖萌"图 ---
            unlimited_image = bool(unlimited_mode and passive_unlimited)
            # 明确问"这是谁/什么角色"才走认角色流程，其余一律当"看个图接话"
            _identify_words = ("这是谁", "什么角色", "认一下", "识别一下", "出自", "哪部", "画师", "出处", "什么游戏")
            image_style = "identify" if any(w in user_clean for w in _identify_words) else "chat"
            image_thinking = None
            _side_quote = int(self.get_config("image_max_side_quote", 768) or 768)
            _side_small = int(self.get_config("image_max_side_small", 448) or 448)
            # 引用图要看清细节（贴纸/立绘/截图），普通发图压小一点就够
            image_max_side = _side_quote if has_quoted_image else _side_small
            final_prompt = user_input
            vision_model = str(self.get_config("vision_model") or "qwen3-vl-plus")
            if image_style == "identify":
                # 认角色要求识图精度：lite/mini 会把「原神 空」认成《GOSICK》的空、
                # 甚至认成《第五人格》园丁，这类必须换 pro（普通看图接话仍旧用便宜模型）
                _pro_model = str(self.get_config("vision_model_pro") or "").strip()
                if _pro_model:
                    vision_model = _pro_model
                    LOG.info("[看图] 认角色 → 用 %s", _pro_model)
            # 带图的消息也可能在干困难任务（"这段代码怎么报错了""帮我调一下这个函数"）：
            # 同样切 pro + 开思考 + 900s/32768（用户 m02043）
            _img_hard_kw = await self._reply_ai_kwargs_checked(user_clean or user_input)
            if _img_hard_kw:
                vision_model = str(_img_hard_kw.get("model_id") or vision_model)
                image_thinking = True
                self._start_hard_progress(event, gid, True)
            if unlimited_image:
                image_thinking = bool(self.get_config("unlimited_image_thinking", True))
                if has_quoted_image:
                    image_max_side = 1024 if image_thinking else _side_quote
                else:
                    # 非引用图：开思考（看代码/报错截图）才给 512，否则 448 就够
                    image_max_side = 512 if image_thinking else _side_small
                user_ctx = self._recent_user_context(gid, user_id)
                nick = sender_name or "群友"
                if user_clean.strip():
                    # 自己配了字：按他说的接，别念画面
                    if image_style == "identify":
                        final_prompt = (
                            f"{user_input}\n（他在问图里的角色是谁：认得出就说名字和出处，"
                            "认不出就老实说认不出来，别瞎编）"
                        )
                    else:
                        final_prompt = f"{user_input}\n（不要复述图片内容，直接说你的反应）"
                    LOG.info("[解除限制模式] 群 %s 看图（配字）上下文=%s", gid, (user_ctx or "-")[:60])
                elif user_ctx:
                    # 之前聊过天：把上下文一起塞进去
                    final_prompt = (
                        f"（{nick}发了一张图，没有配文字。他刚才在这个群里说过：{user_ctx}）\n"
                        "结合他刚说的话题接话，不要复述图片内容，直接给出你的反应，一到两句话。"
                    )
                    LOG.info("[解除限制模式] 群 %s 看图（带上下文）%s", gid, user_ctx[:80])
                elif has_quoted_image:
                    # 引用了一张图 = 明确想让喵喵看，不用再判意图
                    final_prompt = (
                        f"（{nick}引用了这张图，没有配文字）\n"
                        "锐评一下：不要复述图片内容，直接给一句犀利的点评或吐槽，一到两句话。"
                    )
                    LOG.info("[解除限制模式] 群 %s 引用看图→锐评一下", gid)
                else:
                    # 没上下文：要么卖萌（不回），要么想被评价（默认锐评一下）
                    if not bool(self.get_config("unlimited_image_judge", True)):
                        final_prompt = (
                            f"（{nick}只发了一张图、没有配文字）\n"
                            "锐评一下：不要复述图片内容，直接给一句犀利的点评或吐槽，一到两句话。"
                        )
                        LOG.info("[解除限制模式] 群 %s 看图（意图判定已关闭→锐评一下）", gid)
                    else:
                        visual_cat_probe = VisualDarlingChat(
                            base_url=base_url, api_key=api_key, model_id=vision_model
                        )
                        intent = await _ai(
                            visual_cat_probe.classify_image_intent,
                            image_url=image_url, image_path=image_path, max_side=512
                        )
                        if intent == "卖萌":
                            LOG.info("[解除限制模式] 群 %s 只发了一张卖萌图且无上下文，不回复", gid)
                            self._release_speak_slot(gid, _slot)
                            return
                        final_prompt = (
                            f"（{nick}只发了一张图、没有配文字，他大概是想听听大家的看法）\n"
                            "锐评一下：不要复述图片内容，直接给一句犀利的点评或吐槽，一到两句话。"
                        )
                        LOG.info("[解除限制模式] 群 %s 看图（求评价→锐评一下）", gid)
            elif not user_clean.strip() and has_quoted_image:
                final_prompt = "请描述这张图片的内容"
            elif not user_clean.strip() and (has_current_image or has_pending_image) and not quoted_text:
                # 只发图没配字：给视觉模型一句明确的任务，别让它把"用户发了一张图片"当问题
                final_prompt = "（对方只发了一张图片，没有配文字）不要复述画面，直接自然地接一句，一到两句"
            elif has_pending_image and user_clean.strip():
                # 上一条是别人发的图，这条是跟进的话：按这句话接，别念画面
                if image_style == "identify":
                    final_prompt = (
                        f"{user_input}\n（他在问图里的角色是谁：认得出就说名字和出处，"
                        "认不出就老实说认不出来，别瞎编）"
                    )
                else:
                    final_prompt = f"{user_input}\n（不要复述图片内容，直接接这句话）"

            # 攒着的多张图：后台描述过的部分一起塞进去，模型才知道后面几张是什么
            if pending_desc_hint and pending_desc_hint not in final_prompt:
                final_prompt = f"{final_prompt}\n{pending_desc_hint}"

            visual_cat = VisualDarlingChat(
                base_url=base_url, api_key=api_key, model_id=vision_model,
                thinking=image_thinking
            )
            members_desc = await self._get_group_members_desc(event.group_id)
            if image_style == "identify":
                # 认角色走增强链路：pro 自由描述 + trace.moe 出处 + AniList 候选校验
                # （单纯的 pro + 提示词，遇到新番/联名/AI 生成的角色还是会瞎编）
                # 识别阶段不喂任何上下文（2026-11-25 用户反馈）：以前把 final_prompt
                # （里面还带着"结合他刚说的话题接话"）和 history_text 一起塞进去，
                # 模型会被群友的猜测带偏。这里只问"图里是谁"，语气交给下面另一个 LLM。
                _idres = await _ai(
                    identify_character,
                    image_url=image_url,
                    image_path=image_path,
                    base_url=base_url,
                    api_key=api_key,
                    model_id=vision_model,
                    user_prompt="这图里是谁？",
                    history_text="",
                    enable_trace_moe=bool(self.get_config("image_trace_moe", True)),
                    verify_candidates=bool(self.get_config("image_identify_verify", True)),
                    search_mode=str(self.get_config("image_identify_search", "always") or "always"),
                    vote=int(self.get_config("image_identify_vote", 1) or 1),
                    enable_image_search=False,
                    thinking=bool(_img_hard_kw.get("thinking") or False),
                    timeout=float(_img_hard_kw.get("timeout") or 90.0),
                    max_side=image_max_side,
                ) or {}
                ans_result = str(_idres.get("text") or "").strip()
                if _idres.get("trace"):
                    _t = _idres["trace"] or {}
                    LOG.info("[看图] 认角色 trace.moe 命中《%s》 ep=%s",
                             _t.get("title"), _t.get("episode"))
                if not ans_result:
                    ans_result = "喵喵盯着这张图看了半天，没认出这是谁喵~"
                else:
                    # 第二步：把"识别事实"交给带聊天上下文的 LLM，由它组织成一句群聊口吻
                    _fact = str(_idres.get("fact") or "").strip()
                    _guess = str(_idres.get("guess") or "").strip()
                    if _fact or _guess:
                        _line = (f"认出来的角色是：{_fact}" if _fact
                                 else f"没认准，只有候选：{_guess}")
                        _who_prompt = (
                            f"（刚才有人发了张图问这是谁。机器识图的结果——{_line}；"
                            f"把握：{'确定' if _idres.get('confident') else '不太确定'}。\n"
                            "现在用一两句话随口回他：像 QQ 群里接话那样，不要分点、"
                            "不要解释你怎么认出来的、不要科普角色设定；拿不准就说像谁，别硬编。）"
                        )
                        try:
                            _say = await _ai(darling_chat_text,
                                prompt=_who_prompt,
                                base_url=base_url,
                                api_key=api_key,
                                history_text=history_text,
                                enable_web_search=False,
                                group_members_desc=members_desc,
                                extra_system=_speech_hint,
                                thinking=False,
                                max_output_tokens=300,
                            )
                            if _say and str(_say).strip():
                                ans_result = str(_say).strip()
                        except Exception as e:
                            LOG.info("[看图] 认角色回复改写失败（%s），直接用识别原文", e)
                # 图搜补正：不等它，回复先发；搜到了且结论不一样再补一句
                if self.get_config("image_identify_image_search") and (image_url or image_path):
                    self._schedule_identify_followup(
                        event, gid, image_url, image_path,
                        str(_idres.get("fact") or ""), is_group=True)
            else:
                ans_result = await _ai(visual_cat.chat_with_image,
                    image_url=image_url,
                    image_path=image_path,
                    user_prompt=final_prompt,
                    history_text=history_text,
                    group_members_desc=members_desc,
                    max_side=image_max_side,
                    style=image_style,
                    extra_system=_speech_hint,
                    **_img_hard_kw
                )
        else:
            # --- 纯文本聊天（混合触发：关键词粗筛 → AI意图识别 → Function Calling）---
            use_tools = has_reminder_intent(user_input)
            reminder_list = []
            delete_list = []
            # 链接正文补齐（本地抓）= 困难任务判定用原文，正文只垫给回复用
            _link_prompt, _ai_kw = await self._prepare_reply(user_input)
            if _ai_kw:
                self._start_hard_progress(event, gid, True)

            if use_tools:
                # 粗筛命中 → AI 意图识别（判断是否真的要设/删闹钟，避免误触发）
                intent = await _ai(ai_judge_reminder_intent,user_input, base_url, api_key)

                if intent == "create":
                    # AI确认要创建提醒 → 用带创建工具的聊天
                    # 提取消息中@的人（排除bot自己），用于提醒其他人
                    at_ids = extract_at_user_ids(event)
                    if at_ids:
                        LOG.info(f"提醒功能: 检测到@的人 {at_ids}，可用于提醒其他人")
                    if starts_with_mmm:
                        ans_result, reminder_list = await _ai(chat_with_tools,
                            prompt=_link_prompt,
                            base_url=base_url,
                            api_key=api_key,
                            history_text="",
                            at_user_ids=at_ids,
                            group_members_desc=members_desc, extra_system=_speech_hint,
                            **_ai_kw
                        )
                    else:
                        ans_result, reminder_list = await _ai(chat_with_tools,
                            prompt=_link_prompt,
                            base_url=base_url,
                            api_key=api_key,
                            history_text=history_text,
                            at_user_ids=at_ids,
                            group_members_desc=members_desc, extra_system=_speech_hint,
                            **_ai_kw
                        )
                    LOG.info(f"混合触发: AI确认创建提醒意图，使用 Function Calling 模式")
                elif intent == "delete":
                    # AI确认要删除提醒 → 用带删除工具的聊天
                    # 提取@的人：@了谁就列谁的提醒，没@人就列群里所有提醒
                    at_ids = extract_at_user_ids(event)
                    if at_ids:
                        # @了人，列出被@的人的提醒（合并所有@的人的提醒）
                        user_reminders = []
                        for at_uid in at_ids:
                            user_reminders.extend(self.reminder_manager.list_reminders_for_user(
                                at_uid, str(event.group_id), is_private=False))
                        LOG.info(f"删除提醒: @了人 {at_ids}，列出其提醒共 {len(user_reminders)} 条")
                    else:
                        # 没@人，列出当前群中所有提醒（包括帮别人设置的）
                        user_reminders = self.reminder_manager.list_reminders_for_group(str(event.group_id))
                        LOG.info(f"删除提醒: 未@人，列出群内所有提醒共 {len(user_reminders)} 条")
                    reminders_text = self.reminder_manager.format_reminders(user_reminders)
                    ans_result, delete_list = await _ai(chat_with_delete_tools,
                        prompt=_link_prompt,
                        base_url=base_url,
                        api_key=api_key,
                        reminders_text=reminders_text,
                        history_text="" if starts_with_mmm else history_text,
                        at_user_ids=at_ids
                    )
                    LOG.info(f"混合触发: AI确认删除提醒意图，使用 Function Calling 模式")
                else:
                    # AI判断不是闹钟意图 → 正常聊天
                    if starts_with_mmm:
                        ans_result = await _ai(darling_chat_text,
                            prompt=_link_prompt,
                            base_url=base_url,
                            api_key=api_key,
                            history_text="",
                            enable_web_search=False,
                            group_members_desc=members_desc, extra_system=_speech_hint,
                            **_ai_kw
                        )
                    else:
                        ans_result = await _ai(darling_chat_text,
                            prompt=_link_prompt,
                            base_url=base_url,
                            api_key=api_key,
                            history_text=history_text,
                            enable_web_search=True,
                            group_members_desc=members_desc, extra_system=_speech_hint,
                            **_ai_kw
                        )
                    LOG.info(f"混合触发: AI判断非闹钟意图，走正常聊天")
            else:
                # 未命中关键词 → 正常聊天，节省 tools 定义的 ~500 tokens/次
                if starts_with_mmm:
                    ans_result = await _ai(darling_chat_text,
                        prompt=_link_prompt,
                        base_url=base_url,
                        api_key=api_key,
                        history_text="",
                        enable_web_search=False,
                        group_members_desc=members_desc, extra_system=_speech_hint,
                        **_ai_kw
                    )
                else:
                    ans_result = await _ai(darling_chat_text,
                        prompt=_link_prompt,
                        base_url=base_url,
                        api_key=api_key,
                        history_text=history_text,
                        enable_web_search=True,
                        group_members_desc=members_desc, extra_system=_speech_hint,
                        **_ai_kw
                    )

            # 处理提醒创建工具调用
            for reminder_args in reminder_list:
                trigger_ts = reminder_args.get("trigger_timestamp")
                rem_content = reminder_args.get("content", "")
                if not trigger_ts:
                    LOG.error(f"提醒功能: 没解析出触发时间，跳过创建 | {rem_content[:30]}")
                    continue
                if float(trigger_ts) <= time.time() - 60:
                    LOG.warning(f"提醒功能: 触发时间已过去（{datetime.fromtimestamp(float(trigger_ts)).strftime('%Y-%m-%d %H:%M:%S')}），跳过创建")
                    continue
                if rem_content:
                    try:
                        # 如果指定了 target_user_id，提醒那个人；否则提醒创建者本人
                        target_uid = reminder_args.get("target_user_id", "") or str(event.user_id)
                        if target_uid != str(event.user_id):
                            LOG.info(f"提醒功能: 创建提醒其他人的闹钟 target={target_uid}, 内容={rem_content[:30]}")
                        self.reminder_manager.create_reminder(
                            trigger_time=float(trigger_ts),
                            content=rem_content,
                            user_id=target_uid,
                            group_id=event.group_id,
                            repeat_rule=reminder_args.get("repeat_rule", "none"),
                            repeat_weekday=reminder_args.get("repeat_weekday", -1)
                        )
                    except Exception as e:
                        LOG.error(f"创建提醒失败: {e}")

            # 处理提醒删除
            for rem_id in delete_list:
                self.reminder_manager.delete_reminder_by_id(rem_id)

        # --- 去除思考标签 ---
        ans_result = extract_after_think_tag(ans_result, user_clean)

        # --- 模型可以主动选择"这次不接"：发言节奏提示词允许它输出 SKIP 保持沉默 ---
        if self._is_silent_reply(ans_result):
            LOG.info("[发言节奏] 群 %s 模型选择不接这句 | %s", gid, user_clean[:40])
            self._speak_slot.pop(str(gid), None)  # 没说话就把名额还回去，别让下一条白等 15 秒
            self._finish_inflight(gid, _slot)
            self._stop_hard_progress(gid)
            if has_pending_image:
                # 图还没用上：放回去，等下一条接着说，别让图白攒
                self._stash_pending_image(gid, user_id, sender_name, list(pending_images), describe=False)
            return

        # --- 表情包：回复里带 [表情包:名字] 就抠出来，正文照常发，图另外发一张 ---
        ans_result, _meme_name = self._take_meme_name(ans_result)

        # 问句/求助却只甩了个表情包（模型偶尔不听话）：补一句正经文字
        if _meme_name and not ans_result.strip() and self._looks_like_question(user_clean):
            LOG.info("[表情包] 问句只回了表情包，补一句文字 | %s", user_clean[:30])
            _txt = await self._text_answer_for_question(user_clean, base_url, api_key,
                                                        history_text=history_text)
            if _txt:
                ans_result = _txt
            else:
                _meme_name = ""
                ans_result = "这个喵喵得好好想想，等下正经答你喵~"

        # --- 确保喵+波浪线后缀（只发一个表情包、没有正文时不加；活人感模式下短梗/反问保留原味）---
        if ans_result.strip():
            ans_result = ensure_meow_tail(ans_result, allow_bare=human_style_enabled())

        # --- 解析 AI 回复中的 @QQ号/@昵称 标记，转换为真正的 at 消息段 ---
        clean_text, at_qqs = self._parse_at_mentions(ans_result, event.group_id)

        # --- 人类化逐条回复（按喵~分割，无引用，带间隔；如需@群友则带 at 段）---
        if clean_text.strip():
            await self._send_text_messages(event, clean_text, is_group=True, at_user_ids=at_qqs)

        # --- 表情包单独发一张（频控在 _send_meme 里：1 分钟 1 张 / 10 分钟 5 张）---
        _meme_ok = True
        if _meme_name:
            _meme_ok = await self._send_meme(event, _meme_name, str(gid), is_group=True)
        # 本来只想发个表情包，结果没发出去（名字不存在/被频控拦）——别彻底沉默
        if not _meme_ok and not clean_text.strip():
            await self._send_text_messages(event, "喵~", is_group=True)

        # --- 保存机器人完整回复到历史记录（只存一次，不存每条分割消息；纯表情包不占历史）---
        if ans_result.strip():
            self._add_to_history(event.group_id, bot_id, "喵喵", ans_result, is_bot=True)
        # 这条处理完了：把"正在生成"标记摘掉，冷却交给 reply_min_gap（15 秒 CD）
        self._finish_inflight(gid, _slot)

        # --- 更新用户活跃会话时间（30秒窗口，每次交互后重置计时器；按群区分）---
        # 被动接话（解除限制模式下没人点名，喵喵自己插的话）不续活跃窗口：
        # 否则它主动接一句之后，这个用户接下来 30 秒里说的每句话都会被直接回，
        # 等于自己给自己造了一个"必答"窗口，越聊越吵。
        if not passive_unlimited:
            self.active_sessions[(gid, user_id)] = time.time() + 30
        # --- 更新聊天冷却时间（5秒冷却，防刷屏）---
        self.last_chat_time[user_id] = time.time()
        # --- 解除限制模式：记录本群上次回复时间（群级冷却，防止连续接话刷屏）---
        if unlimited_mode:
            self._unlimited_last_reply[str(gid)] = time.time()

    # ----------------------------------------------------------
    # 私聊消息处理
    # ----------------------------------------------------------

    @registrar.qq.on_private_message()
    async def on_private_message(self, event: PrivateMessageEvent):
        self._remember_message(event)
        good_id = str(self.get_config("good_id") or "")
        base_url = str(self.get_config("deepseek_base_url") or "")
        api_key = str(self.get_config("deepseek_api_key") or "")

        if not base_url or not api_key:
            await event.reply(text="（蹭蹭主人）喵喵还没有配置 API 哦喵~")
            return

        if good_id and str(event.user_id) != good_id:
            await event.reply(text="喵喵不能随便和陌生人说话喵~")
            return

        # --- 同一会话正在生成：开始后前 15 秒不接新消息，超过 15 秒允许并发 ---
        _slot = self._reserve_speak_slot(str(event.user_id))
        if not _slot:
            LOG.info("[发言间隔] 私聊 %s 上一条还在处理（前 15 秒），这条先不接", event.user_id)
            return

        plain_text = event.message.text or ""
        # QQ 分享的链接卡片是 json/xml 段，message.text 里没有 →
        # 把卡片里真正的链接补进文本，否则私聊里发链接它根本看不见
        _card_links0 = extract_links(event.raw_message or "")
        if _card_links0 and not any(u in plain_text for u in _card_links0):
            plain_text = (plain_text + " " + " ".join(_card_links0)).strip()
        uid = str(event.user_id)

        # --- 代码运行功能（优先处理）---
        if await self._try_code_run(event, plain_text, uid, is_group=False):
            self._release_speak_slot(str(event.user_id), _slot)
            return

        # --- 带图 +「帮我改成…」→ 图生图（私聊同样支持）---
        # 直接发的一张/多张图、或者引用的图都算；多张一起送进模型当参考图
        if bool(self.get_config("image_edit_enabled", True)) and plain_text.strip():
            _ref_urls: List[str] = []
            _ref_paths: List[str] = []
            try:
                _max_refs = int(self.get_config("image_edit_max_refs", 4) or 4)
            except Exception:
                _max_refs = 4
            _max_refs = max(1, min(10, _max_refs))
            # 引用图优先排在最前面，再拼本条直接发的图（用户 m02043：以前引用的图被丢了）
            _q_url = _q_file = _q_path = None
            try:
                _q_text, _q_url, _q_file, _q_path = await self._get_quoted_message(event)
            except Exception as e:
                LOG.warning("[改图] 私聊取引用消息失败: %s", e)
            if _q_url or _q_file or _q_path:
                _p = _q_path
                if not _p and _q_file:
                    try:
                        _p = await self._get_image_local_path(_q_file) or ""
                    except Exception:
                        _p = ""
                if _q_url or _p:
                    _ref_urls.append(_q_url or "")
                    _ref_paths.append(_p or "")
            for _seg in list(event.message.filter(Image))[-_max_refs:]:
                _u = self._seg_field(_seg, "url") or ""
                _f = self._seg_field(_seg, "file") or ""
                _p = ""
                if _f:
                    try:
                        _p = await self._get_image_local_path(_f) or ""
                    except Exception:
                        _p = ""
                if _u or _p:
                    if (_u and _u in _ref_urls) or (_p and _p in _ref_paths):
                        continue
                    _ref_urls.append(_u)
                    _ref_paths.append(_p)
            if _ref_urls or _ref_paths:
                _nick = (getattr(event.sender, "nickname", "") or "").strip() or "主人"
                if await self._try_image_edit(
                        event, self._chat_key(event), uid, _nick, plain_text,
                        image_url=_ref_urls[0] if _ref_urls else "",
                        image_path=_ref_paths[0] if _ref_paths else None,
                        image_urls=_ref_urls,
                        image_paths=_ref_paths,
                        history_text="", is_group=False):
                    self._release_speak_slot(str(event.user_id), _slot)
                    return

        # 表情包：告诉模型有哪些图可发、怎么发
        _meme_note = self._meme_hint()
        if _meme_note and self._looks_like_question(plain_text):
            _meme_note += "\n（这条是问句或求助：这次用文字正面回答，表情包留到下次。）"

        use_tools = has_reminder_intent(plain_text)
        reminder_list = []
        delete_list = []
        # 链接正文补齐（本地抓）
        _link_prompt, _ai_kw = await self._prepare_reply(plain_text)
        if _ai_kw:
            self._start_hard_progress(event, str(event.user_id), False)

        if use_tools:
            # 粗筛命中 → AI 意图识别
            intent = await _ai(ai_judge_reminder_intent,plain_text, base_url, api_key)

            if intent == "create":
                # AI确认要创建提醒
                ans_result, reminder_list = await _ai(chat_with_tools,
                    prompt=_link_prompt,
                    base_url=base_url,
                    api_key=api_key,
                    history_text="",
                    **_ai_kw
                )
                LOG.info(f"混合触发(私聊): AI确认创建提醒意图，使用 Function Calling 模式")
            elif intent == "delete":
                # AI确认要删除提醒
                user_reminders = self.reminder_manager.list_reminders_for_user(
                    str(event.user_id), "", is_private=True)
                reminders_text = self.reminder_manager.format_reminders(user_reminders)
                ans_result, delete_list = await _ai(chat_with_delete_tools,
                    prompt=_link_prompt,
                    base_url=base_url,
                    api_key=api_key,
                    reminders_text=reminders_text,
                    history_text="",
                    **_ai_kw
                )
                LOG.info(f"混合触发(私聊): AI确认删除提醒意图，使用 Function Calling 模式")
            else:
                # AI判断非闹钟意图 → 正常聊天
                ans_result = await _ai(darling_chat_text,
                    prompt=_link_prompt,
                    base_url=base_url,
                    api_key=api_key,
                    history_text="",
                    enable_web_search=True, extra_system=_meme_note,
                    **_ai_kw
                )
                LOG.info(f"混合触发(私聊): AI判断非闹钟意图，走正常聊天")
        else:
            # 未命中关键词 → 正常聊天，节省 token
            ans_result = await _ai(darling_chat_text,
                prompt=_link_prompt,
                base_url=base_url,
                api_key=api_key,
                history_text="",
                enable_web_search=True, extra_system=_meme_note,
                    **_ai_kw
                )

        # 处理提醒创建工具调用（私聊）
        for reminder_args in reminder_list:
            trigger_ts = reminder_args.get("trigger_timestamp")
            rem_content = reminder_args.get("content", "")
            if not trigger_ts:
                LOG.error(f"提醒功能: 没解析出触发时间，跳过创建 | {rem_content[:30]}")
                continue
            if float(trigger_ts) <= time.time() - 60:
                LOG.warning(f"提醒功能: 触发时间已过去（{datetime.fromtimestamp(float(trigger_ts)).strftime('%Y-%m-%d %H:%M:%S')}），跳过创建")
                continue
            if rem_content:
                try:
                    # 私聊默认提醒本人，target_user_id 留空
                    target_uid = reminder_args.get("target_user_id", "") or str(event.user_id)
                    self.reminder_manager.create_reminder(
                        trigger_time=float(trigger_ts),
                        content=rem_content,
                        user_id=target_uid,
                        repeat_rule=reminder_args.get("repeat_rule", "none"),
                        repeat_weekday=reminder_args.get("repeat_weekday", -1),
                        is_private=True
                    )
                except Exception as e:
                    LOG.error(f"创建私聊提醒失败: {e}")

        # 处理提醒删除（私聊）
        for rem_id in delete_list:
            self.reminder_manager.delete_reminder_by_id(rem_id)

        ans_result = extract_after_think_tag(ans_result, plain_text)
        if self._is_silent_reply(ans_result):
            LOG.info("[发言节奏] 私聊 %s 模型选择不接这句", event.user_id)
            self._stop_hard_progress(str(event.user_id))
            self._release_speak_slot(str(event.user_id), _slot)
            return
        # 表情包：回复里带 [表情包:名字] 就抠出来，正文照发、图另外发一张
        ans_result, _meme_name = self._take_meme_name(ans_result)
        if _meme_name and not ans_result.strip() and self._looks_like_question(plain_text):
            LOG.info("[表情包] 私聊问句只回了表情包，补一句文字")
            _txt = await self._text_answer_for_question(plain_text, base_url, api_key)
            if _txt:
                ans_result = _txt
            else:
                _meme_name = ""
                ans_result = "这个喵喵得好好想想，等下正经答你喵~"
        if ans_result.strip():
            ans_result = ensure_meow_tail(ans_result, allow_bare=human_style_enabled())
        # 人类化逐条回复（按喵~分割，无引用@，带间隔）
        if ans_result.strip():
            await self._send_text_messages(event, ans_result, is_group=False)
        if _meme_name:
            _meme_ok = await self._send_meme(event, _meme_name, self._chat_key(event), is_group=False)
            if not _meme_ok and not ans_result.strip():
                await self._send_text_messages(event, "喵~", is_group=False)
        self._finish_inflight(str(event.user_id), _slot)

    # ================================================================
    # 戳一戳（拍一拍）
    # ================================================================

    async def _answer_poked_message(self, gid: str, uid: str, last: dict):
        """被戳时接住对方"上一句话"：生成一句像样的回复，@ 对方发出去

        只有在"戳之前最后一条群消息就是这个人发的、而且 bot 之后没再说话"时才调用，
        避免已经聊过的内容被重复回答。
        """
        try:
            base_url = str(self.get_config("deepseek_base_url") or "")
            api_key = str(self.get_config("deepseek_api_key") or "")
            if not (base_url and api_key):
                return

            text = str(last.get("content") or last.get("text") or "").strip()
            if not text or text == "[非文本消息]":
                return
            sender_name = str(last.get("name") or "") or "对方"

            history_text = self._get_history(gid)
            members_desc = await self._get_group_members_desc(gid)

            prompt = (
                f"（{sender_name}刚刚戳了戳你，你还没回 {sender_name} 上面那句话）\n"
                f"{sender_name}：{text}"
            )
            ans_result = await _ai(
                darling_chat_text,
                prompt=prompt,
                base_url=base_url,
                api_key=api_key,
                history_text=history_text,
                group_members_desc=members_desc,
            )
            ans_result = extract_after_think_tag(ans_result, text)
            ans_result = (ans_result or "").strip()
            if not ans_result:
                return
            ans_result = ensure_meow_tail(ans_result)

            await self._send_text_messages_group_only(gid, uid, ans_result, at_user_ids=[uid])
            self._add_to_history(gid, "", "喵喵", ans_result, is_bot=True)
            self.active_sessions[(str(gid), str(uid))] = time.time() + _POKE_ACTIVE_SECS
            LOG.info(f"[戳一戳] 接住 {sender_name}({uid}) 的上一句话: {text[:40]}")
        except Exception as e:
            LOG.error(f"[戳一戳] 接上一句话失败: {e}")

    def _poke_replies(self) -> List[str]:
        """预留的戳一戳回话池：config 里的 poke_replies 可整体覆盖"""
        raw = self.get_config("poke_replies")
        replies: List[str] = []
        if isinstance(raw, (list, tuple)):
            replies = [str(x).strip() for x in raw if str(x).strip()]
        if not replies:
            replies = list(DEFAULT_POKE_REPLIES)
        return replies

    @registrar.qq.on_poke()
    async def on_poke(self, event):
        """好友/群友戳 bot 时，从预留回话里随机挑一句回应

        - 好友私聊戳：私聊回一句
        - 群里戳 bot：群里回一句（不 @ 人，避免刷屏），随后：
          · 戳的人进入 30 秒活跃名单（这段时间他再说话，喵喵当作对话延续）
          · 如果戳之前最后一条群消息就是这个人发的、且 bot 之后没再说话，
            再接着那句话补一句像样的回复（@ 对方）
        - 戳的是别人 / 自己戳自己 / 冷却期内：不回应
        """
        try:
            bot_ids = self._bot_self_ids()
            self_id = str(getattr(event, "self_id", "") or "")
            if self_id:
                bot_ids.add(self_id)
            poker = str(getattr(event, "user_id", "") or "")
            target = self._poke_target_id(event)
            gid = getattr(event, "group_id", None)

            if poker and poker in bot_ids:
                return  # 自己戳自己（多端同步）不理会
            if target:
                # 读得到被戳对象：只回应戳 bot 的，戳别人一律不理
                if target not in bot_ids:
                    return
            elif gid:
                # 群里的戳事件读不到 target 时无法确认戳的是不是 bot，宁可不回
                LOG.debug(f"[戳一戳] 群 {gid} 的戳事件缺少 target_id，跳过")
                return
            # 私聊戳读不到 target 时仍按"戳的就是 bot"处理

            key = f"group:{gid}" if gid else f"private:{poker}"
            now = time.time()
            if now - self._poke_last_reply.get(key, 0.0) < _POKE_COOLDOWN_SECS:
                return
            self._poke_last_reply[key] = now

            reply = random.choice(self._poke_replies())
            if gid:
                await self.api.qq.messaging.send_group_msg(str(gid), reply)
            else:
                await self.api.qq.messaging.send_private_msg(str(poker), reply)
            LOG.info(f"[戳一戳] {'群' + str(gid) if gid else '私聊'} {poker} -> {reply}")

            if not gid:
                return

            gid_s = str(gid)
            # 被戳的人进入 30 秒活跃名单：这段时间里他再说话，喵喵会当作对话延续
            self.active_sessions[(gid_s, poker)] = time.time() + _POKE_ACTIVE_SECS

            # 戳之前最后一条群消息如果是这个人发的（且 bot 之后没再说过话），接住那句话回一句
            last = self.last_group_msg.get(gid_s) or {}
            last_uid = str(last.get("user_id", "") or "")
            last_time = float(last.get("time") or 0)
            bot_time = self._bot_last_reply.get(gid_s, 0.0)
            now2 = time.time()
            if (
                last_uid == poker
                and last_time > bot_time
                and now2 - last_time <= _POKE_STALE_SECS
            ):
                await self._answer_poked_message(gid_s, poker, last)
        except Exception as e:
            LOG.error(f"[戳一戳] 回应失败: {e}")
