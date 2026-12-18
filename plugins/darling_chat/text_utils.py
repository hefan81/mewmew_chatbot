"""darling_chat 纯文本工具：去前缀/提取链接/分句/猫尾/提醒意图/@ 提取。"""

import re
from typing import List

from nbot.config import get_bot_qq

from .ai_client import _should_keep_bare_reply
from .common import LOG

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


def extract_at_user_ids(event, bot_qq: str | None = None) -> List[str]:
    """提取消息中@的人的QQ号（排除bot自己）

    用于提醒其他人功能：用户@喵喵 + @小明，创建提醒小明的闹钟
    """
    if bot_qq is None:
        bot_qq = get_bot_qq()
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
