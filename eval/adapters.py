"""把评测用例适配到生产代码中的确定性决策函数。

评测只调用纯函数 / 无状态判定方法，不触发网络、模型或文件写入。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict

from plugins.darling_chat import ai_client, text_utils
from plugins.darling_chat.meme import MemeMixin
from plugins.darling_chat.messaging import MessagingMixin
from plugins.darling_chat.unlimited import UnlimitedMixin
from plugins.rvc_cover import music_api
from plugins.rvc_cover.main import _match_command, _safe_name, _song_label

_MEME = MemeMixin()
_UNLIMITED = UnlimitedMixin()
_MESSAGING = MessagingMixin()


def _strip_bot_prefix(case: Dict[str, Any]) -> str:
    return text_utils.strip_bot_prefix(case["input"]["text"])


def _strip_echo_prefix(case: Dict[str, Any]) -> str:
    return text_utils.strip_echo_prefix(case["input"]["text"], case["input"].get("user_text", ""))


def _extract_after_think_tag(case: Dict[str, Any]) -> str:
    return text_utils.extract_after_think_tag(
        case["input"]["text"], case["input"].get("echo_text", "")
    )


def _clean_cq_codes(case: Dict[str, Any]) -> str:
    return text_utils.clean_cq_codes(case["input"]["text"])


def _extract_links(case: Dict[str, Any]) -> list:
    return text_utils.extract_links(case["input"]["text"], limit=case["input"].get("limit", 3))


def _split_into_sentences(case: Dict[str, Any]) -> list:
    return text_utils.split_into_sentences(case["input"]["text"])


def _ensure_meow_tail(case: Dict[str, Any]) -> str:
    return text_utils.ensure_meow_tail(
        case["input"]["text"], allow_bare=bool(case["input"].get("allow_bare", False))
    )


def _has_reminder_intent(case: Dict[str, Any]) -> bool:
    return text_utils.has_reminder_intent(case["input"]["text"])


def _looks_hard_task(case: Dict[str, Any]) -> bool:
    return ai_client.looks_hard_task(case["input"]["text"])


def _parse_local_datetime(case: Dict[str, Any]) -> Any:
    ts = ai_client.parse_local_datetime(case["input"]["text"])
    if ts is None:
        return None
    # 按本地墙钟时间格式化，保证在任意时区运行结果一致。
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _extract_slang_token(case: Dict[str, Any]) -> str:
    return ai_client.extract_slang_token(case["input"]["text"])


def _should_keep_bare_reply(case: Dict[str, Any]) -> bool:
    return ai_client._should_keep_bare_reply(case["input"]["text"])


def _is_public_http_url(case: Dict[str, Any]) -> bool:
    return ai_client.is_public_http_url(case["input"]["url"])


def _extract_meme_mark(case: Dict[str, Any]) -> list:
    body, name = _MEME._extract_meme_mark(case["input"]["text"])
    return [body, name]


def _looks_like_question(case: Dict[str, Any]) -> bool:
    return _MEME._looks_like_question(case["input"]["text"])


def _is_meow_noise(case: Dict[str, Any]) -> bool:
    return _MEME._is_meow_noise(case["input"]["text"])


def _unlimited_command(case: Dict[str, Any]) -> Any:
    text = case["input"]["text"]
    # 与生产调用顺序一致：状态查询先于开关命令判断。
    if _UNLIMITED._match_unlimited_status(text):
        return None
    return _UNLIMITED._match_unlimited_command(text)


def _unlimited_status(case: Dict[str, Any]) -> bool:
    return _UNLIMITED._match_unlimited_status(case["input"]["text"])


def _unlimited_passive(case: Dict[str, Any]) -> bool:
    i = case["input"]
    return _UNLIMITED._unlimited_passive(
        i["unlimited_mode"],
        i["is_at_bot"],
        i["starts_with_mm"],
        i["starts_with_mmm"],
        i["is_user_active"],
    )


def _pending_follow_needs_judge(case: Dict[str, Any]) -> bool:
    i = case["input"]
    return _UNLIMITED._pending_follow_needs_judge(
        i["has_pending_image"],
        i["has_text"],
        i["is_at_bot"],
        i["starts_with_mm"],
        i["starts_with_mmm"],
    )


def _looks_technical(case: Dict[str, Any]) -> bool:
    return _UNLIMITED._looks_technical(case["input"]["text"])


def _looks_like_image_edit(case: Dict[str, Any]) -> bool:
    return _MESSAGING._looks_like_image_edit(case["input"]["text"])


def _rvc_match_command(case: Dict[str, Any]) -> Any:
    result = _match_command(case["input"]["text"])
    return list(result) if result is not None else None


def _rvc_safe_name(case: Dict[str, Any]) -> str:
    return _safe_name(case["input"]["text"], limit=case["input"].get("limit", 60))


def _rvc_song_label(case: Dict[str, Any]) -> str:
    return _song_label(case["input"]["text"], limit=case["input"].get("limit", 30))


def _music_clean_keyword(case: Dict[str, Any]) -> str:
    return music_api.clean_keyword(case["input"]["text"])


def _music_split_name_artist(case: Dict[str, Any]) -> list:
    return list(music_api._split_name_artist(case["input"]["text"]))


def _music_duration_parse(case: Dict[str, Any]) -> int:
    return music_api._parse_duration(case["input"]["text"])


def _audio_looks_like_audio_url(case: Dict[str, Any]) -> bool:
    return music_api.looks_like_audio_url(case["input"]["text"])


_TaskRunner = Callable[[Dict[str, Any]], Any]

# 顺序决定报告中的任务顺序；group 为能力分组。
TASK_SPECS: Dict[str, Dict[str, Any]] = {
    "strip_bot_prefix": {
        "group": "文本后处理",
        "title": "去除喵喵前缀",
        "description": "去掉模型自报家门的「喵喵：」前缀（支持多行、重复前缀）",
        "metric": "exact",
        "run": _strip_bot_prefix,
    },
    "strip_echo_prefix": {
        "group": "文本后处理",
        "title": "去复读前缀",
        "description": "去掉模型复读用户原话时带出的「标签：」前缀",
        "metric": "exact",
        "run": _strip_echo_prefix,
    },
    "extract_after_think_tag": {
        "group": "文本后处理",
        "title": "剥离思考标签",
        "description": "去除 </think> 前的内容并清理前缀",
        "metric": "exact",
        "run": _extract_after_think_tag,
    },
    "clean_cq_codes": {
        "group": "文本后处理",
        "title": "清理 CQ 码",
        "description": "移除 CQ 码，保留 @QQ号 供模型理解",
        "metric": "exact",
        "run": _clean_cq_codes,
    },
    "extract_links": {
        "group": "文本后处理",
        "title": "提取链接",
        "description": "从文本和 QQ 卡片中提取 http(s) 链接并过滤图片资源地址",
        "metric": "list",
        "run": _extract_links,
    },
    "split_into_sentences": {
        "group": "文本后处理",
        "title": "按喵波浪线分句",
        "description": "按「喵+波浪线」切分回复，保留句末标点",
        "metric": "list",
        "run": _split_into_sentences,
    },
    "ensure_meow_tail": {
        "group": "文本后处理",
        "title": "统一猫尾",
        "description": "回复结尾规整为「喵~」，并覆盖活人感 allow_bare 分支",
        "metric": "exact",
        "run": _ensure_meow_tail,
    },
    "has_reminder_intent": {
        "group": "意图与路由",
        "title": "提醒意图",
        "description": "关键词/时间表达粗判是否需要提醒工具",
        "metric": "binary",
        "run": _has_reminder_intent,
    },
    "looks_hard_task": {
        "group": "意图与路由",
        "title": "困难任务粗筛",
        "description": "粗筛是否值得升级到强模型处理",
        "metric": "binary",
        "run": _looks_hard_task,
    },
    "parse_local_datetime": {
        "group": "意图与路由",
        "title": "本地时间解析",
        "description": "解析模型给出的本地日期时间并返回本地墙钟时间",
        "metric": "exact",
        "run": _parse_local_datetime,
    },
    "extract_slang_token": {
        "group": "意图与路由",
        "title": "缩写识别",
        "description": "识别整条消息是否为待联网查询的英文/拼音缩写",
        "metric": "exact",
        "run": _extract_slang_token,
    },
    "should_keep_bare_reply": {
        "group": "意图与路由",
        "title": "短回复保留原样",
        "description": "活人感模式下短梗/反问/代码块等不强行补「喵~」",
        "metric": "binary",
        "run": _should_keep_bare_reply,
    },
    "is_public_http_url": {
        "group": "意图与路由",
        "title": "公网链接校验",
        "description": "链接抓取前拒绝 localhost、内网 IP 和非 http(s) 地址",
        "metric": "binary",
        "run": _is_public_http_url,
    },
    "extract_meme_mark": {
        "group": "表情包决策",
        "title": "提取表情包标记",
        "description": "从回复中抠出 [表情包:名字]，返回正文与名字",
        "metric": "list",
        "run": _extract_meme_mark,
    },
    "looks_like_question": {
        "group": "表情包决策",
        "title": "提问判断",
        "description": "问句/求助不允许只用一张表情包糊弄",
        "metric": "binary",
        "run": _looks_like_question,
    },
    "is_meow_noise": {
        "group": "表情包决策",
        "title": "纯语气词判断",
        "description": "回复只有「喵~」等语气词时视为没有正文",
        "metric": "binary",
        "run": _is_meow_noise,
    },
    "unlimited_command": {
        "group": "解除限制模式",
        "title": "开/关命令识别",
        "description": "识别解除限制模式的开启、关闭或非命令（三分类）",
        "metric": "multiclass",
        "run": _unlimited_command,
    },
    "unlimited_status": {
        "group": "解除限制模式",
        "title": "状态查询识别",
        "description": "识别「解除限制状态」这类查询命令",
        "metric": "binary",
        "run": _unlimited_status,
    },
    "unlimited_passive": {
        "group": "解除限制模式",
        "title": "被动触发判断",
        "description": "解除限制模式下消息是否没有点名、由喵喵自行判断",
        "metric": "binary",
        "run": _unlimited_passive,
    },
    "pending_follow_needs_judge": {
        "group": "解除限制模式",
        "title": "先图后文裁判",
        "description": "发图后紧接文字是否先跑「要不要接话」判断",
        "metric": "binary",
        "run": _pending_follow_needs_judge,
    },
    "looks_technical": {
        "group": "解除限制模式",
        "title": "技术话题粗判",
        "description": "关键词粗判技术/排障话题，用于少插话提示",
        "metric": "binary",
        "run": _looks_technical,
    },
    "looks_like_image_edit": {
        "group": "改图触发",
        "title": "改图触发词",
        "description": "粗筛这句话是否像要求对图片动手",
        "metric": "binary",
        "run": _looks_like_image_edit,
    },
    "rvc_match_command": {
        "group": "RVC / 音乐",
        "title": "RVC 指令解析",
        "description": "解析翻唱/清唱/取消等指令与参数，区分正常说话",
        "metric": "exact",
        "run": _rvc_match_command,
    },
    "rvc_safe_name": {
        "group": "RVC / 音乐",
        "title": "RVC 文件名清洗",
        "description": "把歌名清洗成安全的文件名并截断长度",
        "metric": "exact",
        "run": _rvc_safe_name,
    },
    "rvc_song_label": {
        "group": "RVC / 音乐",
        "title": "RVC 歌名标签",
        "description": "从「歌名 - 歌手」中提取给文件名用的歌名",
        "metric": "exact",
        "run": _rvc_song_label,
    },
    "music_clean_keyword": {
        "group": "RVC / 音乐",
        "title": "歌曲关键词清洗",
        "description": "去掉「帮我翻唱一首…吧喵~」等噪音词",
        "metric": "exact",
        "run": _music_clean_keyword,
    },
    "music_split_name_artist": {
        "group": "RVC / 音乐",
        "title": "歌名歌手拆分",
        "description": "拆分「晴天 周杰伦」「晴天-周杰伦」等写法",
        "metric": "list",
        "run": _music_split_name_artist,
    },
    "music_duration_parse": {
        "group": "RVC / 音乐",
        "title": "时长解析",
        "description": "把 B 站返回的 m:ss / h:mm:ss 转成秒",
        "metric": "exact",
        "run": _music_duration_parse,
    },
    "audio_looks_like_audio_url": {
        "group": "RVC / 音乐",
        "title": "音频直链判断",
        "description": "判断 URL 是否为可直接下载的音频直链",
        "metric": "binary",
        "run": _audio_looks_like_audio_url,
    },
}
