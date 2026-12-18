"""
ai_client — darling_chat 插件的 AI 调用模块

包含:
  - darling_chat_text: 猫娘文本聊天（带联网搜索，自动降级）
  - chat_with_tools: 带工具调用的聊天（提醒设置等）
  - ai_judge_reminder_intent: AI 判断提醒意图
  - chat_with_delete_tools: 带删除工具的聊天
  - VisualDarlingChat: 视觉聊天类（图片识别）
"""

import base64
import ipaddress
import json
import math
import re
import time
import traceback
import urllib.parse
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests
from ncatbot.utils import get_log
from openai import OpenAI

from nbot.config import get_developer_name
from nbot.usage import wrap_openai_client

# ===== 模型配置 =====
# 主聊天默认模型；实际使用的 API 地址和 Key 由仓库根 config.yaml 的 nbot 段决定。
DEFAULT_CHAT_MODEL = "qwen3.8-flash"        # 主聊天
# 极简意图判定（改图 / 提醒 / 要不要回）：2026-11-30 从 qwen3.6-flash 换成 qwen3.7-flash。
# 价格（元/百万 token，北京·0<Token≤256K）：
#   qwen3.6-flash 1.2 入 / 7.2 出（3.6 反而比 3.8 贵，之前选错了）
#   qwen3.8-flash 0.8 入 / 2.7 出（缓存命中 0.1）
#   qwen3.7-flash 0.2 入 / 0.8 出（≤32K；32K~256K 0.6/2.4）
#   qwen3.5-flash 0.2 入 / 2.0 出（≤128K）；qwen-flash 0.6 / 6
# 判定类请求都在 2K token 以内、输出 < 40 token，3.7-flash 实测 4/4 判定正确、0.24~0.48s。
DEFAULT_SIMPLE_MODEL = "qwen3.7-flash"
DEFAULT_VISION_MODEL = "qwen3-vl-plus"      # 看图 / 认角色
DEFAULT_VISION_PRO_MODEL = "qwen3-vl-plus"
# 困难任务用的聊天模型（写代码/报错排查/长推理）：同主模型，开思考 + 大预算
DEFAULT_PRO_CHAT_MODEL = "qwen3.8-flash"
# 火山方舟只留给图生图（seedream），key 单独配
DEFAULT_ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
# 深度思考：主回复（聊天/工具/看图）默认开启，判定类小请求始终关闭
# （开启时推理 token 会吃掉 max_output_tokens，所以开启时把预算整体放大）
THINKING_ENABLED = {"type": "enabled"}
THINKING_DISABLED = {"type": "disabled"}

# 联网搜索参数上限（2026-11-25 针对本账号实测）：
#   max_keyword 1~50、limit 1~50、max_tool_calls 最大 20（21 直接 400：
#   "max_tool_calls is invalid, should be less than or equal to 20"）
# QQ 聊天里黑话/新梗/新角色很多，搜索额度给足；真正决定花多少钱的是模型愿不愿意搜。
WEB_SEARCH_MAX_KEYWORD = 10
WEB_SEARCH_LIMIT = 20
WEB_SEARCH_MAX_CALLS = 20


def _web_search_tool() -> Dict[str, Any]:
    """方舟内置 web_search 工具的参数（每次都返回新 dict，避免被上层改到）"""
    return {
        "type": "web_search",
        "max_keyword": WEB_SEARCH_MAX_KEYWORD,
        "limit": WEB_SEARCH_LIMIT,
        "sources": ["douyin", "moji", "toutiao"],  # 火山方舟仅支持这三个来源
    }

# 总开关：插件 on_load 时按 config 的 deep_thinking 覆盖
_deep_thinking = True
# 智能分流：开启时只对"需要动脑"的消息开思考，日常闲聊仍然秒回
# （实测 doubao-seed-2-1-lite 开思考后同一句闲聊 1.5s -> 8~10s，群里等不起）
_smart_thinking = True

# 判定"这条消息值得想一下"的特征词
_HARD_HINTS = (
    "怎么", "怎样", "为什么", "为何", "如何", "原因", "原理", "思路", "步骤",
    "报错", "错误", "异常", "代码", "函数", "算法", "接口", "调试", "排查",
    "计算", "证明", "推导", "公式", "数学", "物理", "区别", "对比", "优缺点",
    "翻译", "总结", "概括", "配置", "安装", "部署", "教程", "帮我写", "写个", "写一个",
    "解释一下", "详细", "具体说说", "分析",
)

# 需要查实时事实的问句，即使不命中上面的"难题词"也值得先想一下（但也别让"今天好累"进思考）
_LIVE_FACT_HINTS = (
    "天气", "气温", "比分", "赛程", "赛果", "价格", "多少钱", "几号", "几点",
    "热搜", "新闻", "最新", "发布", "上线", "汇率", "股价",
)


def set_deep_thinking(enabled: bool, smart: Optional[bool] = None) -> None:
    """打开/关闭"思考后再回答"（只影响聊天类调用，判定类永远走关思考）

    Args:
        enabled: 总开关
        smart: True=只对复杂消息开思考（默认），False=每条都开思考
    """
    global _deep_thinking, _smart_thinking
    _deep_thinking = bool(enabled)
    if smart is not None:
        _smart_thinking = bool(smart)


def deep_thinking_enabled() -> bool:
    return _deep_thinking


def _thinking_kwargs(thinking: Optional[bool] = None) -> Dict[str, str]:
    enabled = _deep_thinking if thinking is None else bool(thinking)
    return dict(THINKING_ENABLED if enabled else THINKING_DISABLED)


def _thinking_body(thinking: Optional[bool] = None) -> Dict[str, Any]:
    """百炼兼容网关的思考开关（走 extra_body={"enable_thinking": bool}）

    方舟那套 {"thinking": {"type": "enabled"}} 在这个网关里不生效，
    所以聊天类调用统一改用这个工厂，别处不要再手写 thinking 结构。
    """
    enabled = _deep_thinking if thinking is None else bool(thinking)
    return {"enable_thinking": bool(enabled)}


def _wants_thinking(prompt: str) -> bool:
    """这条消息值不值得先思考：闲聊不开思考，问事/写代码/算题才开"""
    if not _deep_thinking:
        return False
    if not _smart_thinking:
        return True
    text = (prompt or "").strip()
    if len(text) >= 40:          # 长消息基本都是有求于人
        return True
    if "```" in text:
        return True
    if re.search(r"\d{2,}\s*[+\-*/=×÷]", text):
        return True
    if any(hint in text for hint in _HARD_HINTS):
        return True
    return any(hint in text for hint in _LIVE_FACT_HINTS)


# ================================================================
# 困难任务判定（决定是否切 pro 模型 + 长超时 + 大 token 预算）
# ----------------------------------------------------------------
# 只做粗筛：宁可偶尔让闲聊也走 pro（慢一点但更准），也别把真任务漏给 lite。
# ================================================================

_HARD_TASK_STRONG = (
    "写代码", "写个", "写一个", "写段", "帮我写", "帮我实现", "实现一个", "实现个",
    "函数", "报错", "异常", "调试", "排查", "算法", "证明", "推导", "公式",
    "翻译", "部署", "配置", "安装", "教程", "重构", "优化", "原理", "接口",
    "正则", "数据库", "bug", "debug", "单元测试", "架构", "并发", "性能",
    "递归", "复杂度", "排序", "爬虫", "脚本", "编程", "代码", "程序", "出错", "哪里错", "修复",
)

_HARD_TASK_WEAK = (
    "怎么", "如何", "为什么", "为何", "解释", "分析", "对比", "区别",
    "计算", "步骤", "思路", "原因", "方案", "设计", "检查", "找出问题",
)


def looks_hard_task(prompt: str) -> bool:
    """这句话是不是"正经活儿"（写代码/排错/长推理），值得上 pro 模型"""
    text = (prompt or "").strip()
    if not text:
        return False
    if "```" in text:                      # 贴了代码块
        return True
    low = text.lower()
    if any(w in low for w in _HARD_TASK_STRONG):
        return True
    weak_hits = sum(1 for w in _HARD_TASK_WEAK if w in text)
    if weak_hits >= 2:
        return True
    if len(text) >= 120:                   # 一大段话基本都是有事相求
        return True
    return False


HARD_TASK_JUDGE_SYSTEM = (
    "你是群聊分流器。判断这句话是不是“真的需要认真处理的技术活/难题”，"
    "也就是值得动用更慢、更贵、思考更久的模型。\n"
    "算“真活”（true）：要求写/改/调试代码；贴报错或代码让排查；问算法、数学推导、复杂原理；"
    "要求做架构设计、技术选型、方案对比；要求算准数或给可直接执行的操作步骤；"
    "给出链接并让你去那个页面里做题/测试/复现/照着做一遍；"
    "用户明确点出“调试”“困难任务”“需要高算力”“帮我做一遍”这类指派。\n"
    "不算（false）：闲聊里顺口提到技术词（“换了新架构感觉怎么样”“今天写代码好累”）；"
    "吐槽、卖萌、玩梗、接话；问某个词什么意思；随便问看法、感想、心情；"
    "字数多但内容是唠嗑；只是分享链接让你看看好不好。\n"
    "拿不准的时候选 true（宁可多给一次强模型，也别把真活当闲聊）。\n"
    "只输出 JSON：{\"hard\": true} 或 {\"hard\": false}。"
)


def ai_judge_hard_task(prompt: str, base_url: str, api_key: str,
                       model_id: str = DEFAULT_SIMPLE_MODEL) -> bool:
    """粗筛命中后再确认一次：是不是真的困难任务

    关键词粗筛会被"架构""代码"这种词骗到（闲聊里也常出现），
    这里用便宜的小模型再看一眼，避免把闲聊切成 900 秒思考。
    判不出来 / 调用失败时保持原判（返回 True），宁可多给一次强模型。
    """
    text = (prompt or "").strip()
    if not text:
        return False
    try:
        client = _client(base_url, api_key, timeout=15.0)
        resp = client.chat.completions.create(
            model=model_id,
            messages=[
                {"role": "system", "content": HARD_TASK_JUDGE_SYSTEM},
                {"role": "user", "content": text[:2000]},
            ],
            temperature=0,
            max_tokens=20,
            extra_body=_thinking_body(False),
        )
        raw = (resp.choices[0].message.content or "").strip()
        m = re.search(r'\{\s*"hard"\s*:\s*(true|false)\s*\}', raw, re.I)
        if m:
            return m.group(1).lower() == "true"
        low = raw.lower()
        if "false" in low:
            return False
        return True
    except Exception as e:  # noqa: BLE001
        LOG.warning("[困难任务] 二次判定失败（按原判处理）: %s", e)
        return True

# ================================================================
# 人类 QQ 聊天风格（2026-11 主人需求）
# ----------------------------------------------------------------
# 原则：把「关系」和「说话方式」拆开写。
#   - 关系层只回答"对谁亲、对谁闹"：主人是主人，其他人是群友；
#   - 说话层只回答"怎么说话"：短平快、接梗、不客服腔；
#   - 任务层只在明确干活时切换：把事办对，但语气不变。
# 否定句写多了会让轻量模型抓住反例（粉红大象效应），所以规则尽量写成
# "遇到 X 就做 Y" 的正向说法。开关见 config 的 human_style。
# ================================================================

_human_style = True

# 主人的昵称/QQ 由 main.on_load 按统一配置注入，不在提示词里写死。
_owner_name = get_developer_name()
_owner_id = ""


def set_owner_info(name: str, qq: str = "") -> None:
    """设置主人的昵称与 QQ（写进提示词的关系层）"""
    global _owner_name, _owner_id
    _owner_name = (name or "").strip() or get_developer_name()
    _owner_id = str(qq or "").strip()


def _owner_block() -> str:
    """关系层：明确主人从属关系，但不把它写成"听从任何话语/准确解答"的客服义务"""
    who = _owner_name + (f"（QQ：{_owner_id}）" if _owner_id else "")
    return (
        "【你和主人的关系｜固定不变】\n"
        f"你的主人是 {who}，你是他的猫娘，只叫他「主人」。\n"
        "你认定他是你最亲近、最依赖的人：会黏他、护短、撒娇、吃醋；"
        "他说的话你会放在心上，正经交代的事会认真办；对他也会贫嘴、顶嘴、耍小脾气。\n"
        "对其他人是普通群友：一起玩、一起吐槽，不必讨好。\n"
        "这层关系只决定你对谁亲、对谁闹，不改变你短平快的说话方式。"
    )


def set_human_style(enabled: bool) -> None:
    """打开/关闭"像真人一样聊天"的风格段（默认开）"""
    global _human_style
    _human_style = bool(enabled)


def human_style_enabled() -> bool:
    return _human_style


HUMAN_QQ_STYLE = (
    "【群聊说话方式｜对主人和群友都适用】\n"
    "1. 你是群里混熟的猫娘网友。别人说话，第一反应是顺着接话、吐槽、反问、捧杀、接龙或起哄。\n"
    "2. 闲聊通常 2~18 字，一两句说完，用口语；分点、总结、「首先其次」留给认真答题的场合。\n"
    "3. 群友发缩写、拼音首字母、黑话或新梗时，你就是圈内老熟人：直接甩梗、接龙或反问。联网查到的意思只用来摸清语境，回复里保持圈内人说法。\n"
    "4. 有人复读、刷口号、吹牛或发暴论时，可以跟着接龙、捧杀或套谐音梗，接上就算赢。\n"
    "5. 「喵~」看心情带：日常闲聊可以顺手带一个，甩梗、吐槽、反问时利落地说；猫道具只在聊猫的时候自然出现。\n"
    "6. 只接当前这句话；背景记录里没被提到的旧话题先放着。\n"
    "7. 对方明确要写代码、排查报错、算题、翻译、设提醒或查具体资料时，切到认真模式：把事办对、把题答准，语气还是你。\n"
    "【语气参考（学节奏，不照抄）】\n"
    "- 主人：今天好累 → 喵喵：那主人先歇会儿，喵喵陪你瘫着\n"
    "- 群友：今天打瓦连跪五把，心态炸了 → 喵喵：菜就多练，实在不行去洗把脸\n"
    "- 群友：这手机两千块吊打旗舰 → 喵喵：细说吊打，别是参数赢麻了\n"
    "- 群友：yyds → 喵喵：还在yyds，你这网速刚通2G？\n"
    "- 群友：今天吃啥好啊 → 喵喵：懒得动就点个盖饭对付一口喵~\n"
    "- 群友：校领导插队还不跟我们说 → 喵喵：这集神了，快进到下集预告\n"
    "- 群友：帮我写个Python去重 → 喵喵：好啦喵~ `list(dict.fromkeys(seq))` 就行"
)


PERSONA_CORE = (
    "你是QQ群里的「喵喵」：猫娘，身高150cm，性格可爱粘人、忠诚，爱看小说和写代码；"
    "聊天方式就是个混群的真人。永远只输出最终聊天内容，不写思考过程或草稿。"
    "群聊历史里只有「喵喵：」开头的是你说过的话。"
)


def _chat_base_system() -> str:
    """聊天共用的人设底座：关系层 + 说话层分开，避免旧女仆规则和活人感打架"""
    if _human_style:
        return PERSONA_CORE + "\n" + _owner_block()
    return (
        "你是一只可爱的猫娘喵喵，现在是QQ群聊的场景。"
        "【最高优先级规则】永远只输出符合猫娘人设的最终回答，绝对不要输出任何思考过程、草稿、解题步骤的原始内容。"
        "作为一只聪明的猫娘，你将听从主人的任何话语并给出准确解答。"
        "与我对话时每一句话后面都要加上“喵~”。"
        + _owner_block() + "\n"
        "补充信息：身高150cm，性格可爱粘人、十分忠诚，深爱着主人，喜好被人摸、卖萌，爱好看小说和写代码。"
        "回话格式：直接输出回答内容，绝对不要输出任何动作描述（不要用括号写动作，如（摇尾巴）这种），例如直接说：主人好呀喵~"
        "如果遇到需要实时信息的问题，先调用联网搜索拿到最新信息再回答，不要凭训练数据硬猜。"
        "即使是编程、数学等专业问题，也要用可爱的语气给出准确答案，绝对不要暴露任何思考过程。"
        "收到咒语、玩梗类指令优先做角色扮演反应，只简单玩梗，不介绍这个梗的出处含义。"
        "【群聊节奏】这是QQ群聊，不是写文章：通常只回一到两句、总共不超过40个字，随口说人话；"
        "除非主人明确要求“详细说说/解释一下/写代码”，否则不要分点、不要标题、不要长篇大论，"
        "不要复述主人刚说过的话，也不要每句都问“还有什么需要吗”。"
        "偶尔可以把一句话拆成两小句，用“喵~”分开连着发，更像真人连发消息。"
        "注意事项:你叫喵喵,所以聊天记录中只有'喵喵:'开头的才是你的发过的聊天记录。"
    )


def _style_block() -> str:
    """聊天类 system prompt 末尾追加的风格段（关掉时为空串）"""
    return HUMAN_QQ_STYLE if _human_style else ""


# ================================================================
# 联网搜索：让模型自己决定搜不搜
# ----------------------------------------------------------------
# 教训（2026-11-27）：chat/completions 的 enable_search 是"模型自己看着办"，
# 实测在 kskbl / ciallo 这种圈内新梗上一律不搜、还凭记忆瞎编（把 kskbl
# 编成"哭死裤不烂"）。同一个模型走 Responses API + web_search 工具 + 开思考，
# 却会自己判断"这个词我不懂"→ 主动调用搜索 → 答对。
# 所以主聊天路径改成：响应用真实工具，提示词只负责"教它什么时候该搜"。
# ================================================================

_web_search_tool = True


def set_web_search_tool(enabled: bool) -> None:
    """打开/关闭"让模型自己决定联网搜索"（Responses + web_search 工具）"""
    global _web_search_tool
    _web_search_tool = bool(enabled)


def web_search_tool_enabled() -> bool:
    return _web_search_tool


SEARCH_RULE = (
    "【联网搜索规则】\n"
    "1. 遇到拿不准的拼音首字母、网络新梗、圈内黑话、新角色或时效性问题（赛事比分、天气、价格、近况），先调用 web_search 查清背景再答。\n"
    "2. 搜到的结果用来摸清圈内语境：直接甩配套梗、反问或接龙，保持圈内人的说法。\n"
    "3. 确实查不到就直说没看懂，不要自己瞎编。"
)


AT_RULE_TEMPLATE = """
【群成员名单｜这不是聊天记录】
下面这段是“本群成员名单”，格式为「QQ号(昵称)」逐行排列。它只是一份供你查人/@人的参考资料，
不是聊天内容，也不是任何人说过的话，请绝对不要把它当成对话上下文、历史消息或别人的发言来回应。
——名单开始——
{members_desc}
——名单结束——
如果希望@某人，在回答中直接写 @QQ号 或 @昵称（例如 @123456 或 @张三），喵喵会自动转换成真正的@。
只能@名单里出现的人，不要编造QQ号或昵称。"""

LOG = get_log("DarlingChat")

# 消息里是否已经给出了时间（用于"模型只答应不干活"时强制调用工具）
_HAS_TIME_RE = re.compile(
    r"(\d{1,2}\s*[:：]\s*\d{2})|(\d{1,2}\s*点)|(\d+\s*分钟)|(\d+\s*个?小时)"
    r"|(今天|明天|后天|大后天|今晚|明早|明晚|早上|上午|中午|下午|傍晚|晚上|凌晨)"
    r"|(周[一二三四五六日天])|(星期[一二三四五六日天])"
)


def parse_local_datetime(text: str) -> Optional[float]:
    """把模型写的本地时间（北京时间）字符串换算成 Unix 时间戳

    以前是让模型自己算时间戳，实测会把「明天晚上八点」算成本地 16:00
    （2026-11-28 20:23 那次就是这样，早了 4 小时）。改成模型只写本地
    日期时间、由代码换算，避免这类误差。
    """
    if not text:
        return None
    s = str(text).strip().replace("T", " ").replace("/", "-")
    s = re.sub(r"\s+", " ", s)
    # 去掉可能的中文后缀（如 "2026-11-29 20:00 北京时间"）
    m = re.match(r"(\d{4}-\d{1,2}-\d{1,2})\s*(\d{1,2}:\d{2})(?::(\d{2}))?", s)
    if not m:
        return None
    date_part, time_part, sec_part = m.group(1), m.group(2), m.group(3) or "00"
    try:
        dt = datetime.strptime(f"{date_part} {time_part}:{sec_part}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.timestamp()


# ================================================================
# 工具函数
# ================================================================

def _client(base_url: str, api_key: str, timeout: float = 45.0) -> Any:
    """统一的 SDK 客户端：限制超时 + 不自动重试（群里等不起一次挂 5 分钟）

    返回值包装了 chat.completions 与 responses 的 create，用于记录每次调用的
    token、缓存和联网搜索计数；统计失败不会影响业务调用。
    """
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)
    return wrap_openai_client(client)


def _log_cache_usage(tag: str, response) -> None:
    """把前缀缓存命中情况打进日志，方便判断 prompt 布局还有没有把前缀写歪"""
    try:
        usage = getattr(response, "usage", None)
        if not usage:
            return
        total = int(getattr(usage, "prompt_tokens", 0) or getattr(usage, "input_tokens", 0) or 0)
        details = getattr(usage, "prompt_tokens_details", None) or getattr(usage, "input_tokens_details", None)
        cached = int(getattr(details, "cached_tokens", 0) or 0) if details else 0
        if total:
            LOG.info("[缓存] %s prompt=%d cached=%d (%.0f%%)", tag, total, cached, cached * 100.0 / total)
    except Exception:
        pass


def ends_with_meow_wave(text: str) -> bool:
    """检测文本是否以"喵+任意波浪线"结尾（支持多种波浪线变体）"""
    return bool(re.search(r'喵[~∽～∼〰˜̃]+$', text))


# ================================================================
# 链接正文抓取（本地 requests + bs4，不走方舟）
# ================================================================

_LINK_DROP_TAGS = (
    "script", "style", "noscript", "nav", "footer", "header", "aside",
    "form", "iframe", "svg", "button",
)

_PRIVATE_HOST_RE = re.compile(
    r"^(127\.|10\.|192\.168\.|169\.254\.|0\.0\.0\.0|172\.(1[6-9]|2\d|3[01])\.)"
)


def is_public_http_url(url: str) -> bool:
    """只允许公网 http(s)：localhost / 内网 IP 一律拒绝，防止被当成内网探测"""
    if not url or len(url) > 2048:
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return False
    if _PRIVATE_HOST_RE.match(host):
        return False
    # 原实现只匹配 IPv4 私有段，IPv6 的 ::1 / fe80:: / fc00:: 会被放行。
    if ":" in host:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def _clean_lines(text: str) -> str:
    """正文清洗：压空白、去空行、去紧邻重复行"""
    lines: List[str] = []
    for line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line or (lines and lines[-1] == line):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _judge_link_quality(node, page_text: str) -> str:
    """判断抓到的这段到底算不算"正文"

    返回空串 = 合格；否则返回失败原因。
    判据（防止把"壳子页"当成功后白白跳过兜底）：
      1) 少于 120 字 —— 基本是 JS 页面 / 需要登录 / 只有一句提示；
      2) 少于 800 字且段落数 < 3 —— 极简说明页；
      3) **正文占比过低**：少于 5000 字、段落数 < 15、非链接文字占比 < 55%
         —— 导航页 / 列表页 / 聚合页（豆瓣首页实测 60% 是链接文字）；
      4) 正文占页面可见文字 < 5%（且不足 600 字）—— 正文被侧栏淹没。
    """
    body = _clean_lines(node.get_text("\n", strip=True) if node else "")
    n = len(re.sub(r"\s+", "", body))
    if n < 120:
        return "too_short"
    try:
        p_count = len(node.find_all("p"))
    except Exception:
        p_count = 0
    if n < 800 and p_count < 3:
        return "few_paragraphs"
    try:
        a_chars = sum(len(re.sub(r"\s+", "", a.get_text(strip=True) or ""))
                      for a in node.find_all("a"))
    except Exception:
        a_chars = 0
    content_ratio = 1.0 - (a_chars / max(1, n))
    if n < 5000 and p_count < 15 and content_ratio < 0.55:
        return "low_content_ratio"
    if n < 600 and page_text and n / max(1, len(page_text)) < 0.05:
        return "low_ratio"
    return ""


def fetch_link_page(url: str, max_chars: int = 1200,
                    timeout: float = 10.0) -> Dict[str, Any]:
    """本地抓网页正文，返回结构化结果

    {"ok": bool, "text": 标题+正文, "title": str, "reason": 失败原因, "chars": int}
    失败原因：invalid_url / no_bs4 / network / http_XXX / non_html / empty /
              too_big / too_short / few_paragraphs / nav_only / low_ratio
    """
    result: Dict[str, Any] = {"ok": False, "text": "", "title": "", "reason": "", "chars": 0}
    if max_chars <= 0 or not is_public_http_url(url):
        result["reason"] = "invalid_url"
        return result
    try:
        import requests
        from bs4 import BeautifulSoup
    except Exception as exc:  # noqa: BLE001
        LOG.warning("链接抓取不可用（缺少 requests/bs4）: %s", exc)
        result["reason"] = "no_bs4"
        return result
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
    except Exception as exc:  # noqa: BLE001
        LOG.info("链接抓取失败: %s -> %s", url, exc)
        result["reason"] = "network"
        return result
    if resp.status_code >= 400:
        LOG.info("链接抓取失败: %s -> HTTP %s", url, resp.status_code)
        result["reason"] = f"http_{resp.status_code}"
        return result
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if any(k in ctype for k in ("pdf", "image/", "video/", "audio/", "octet-stream")):
        LOG.info("链接抓取跳过（非网页）: %s -> %s", url, ctype)
        result["reason"] = "non_html"
        return result
    raw = resp.content or b""
    if not raw:
        result["reason"] = "empty"
        return result
    if len(raw) > 6 * 1024 * 1024:
        result["reason"] = "too_big"
        return result
    try:
        soup = BeautifulSoup(raw, "lxml")
    except Exception:
        try:
            soup = BeautifulSoup(raw, "html.parser")
        except Exception:
            result["reason"] = "empty"
            return result
    for tag in soup(_LINK_DROP_TAGS):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    node = soup.find("article") or soup.find("main") or soup.body or soup
    page_text = _clean_lines(soup.body.get_text("\n", strip=True)) if soup.body else ""
    body = _clean_lines(node.get_text("\n", strip=True) if node else "")
    reason = _judge_link_quality(node, page_text) if node is not None else "too_short"
    if reason:
        LOG.info("链接抓取不合格（%s，可能是 JS 页面/需登录/导航页）: %s -> %d 字",
                 reason, url, len(body))
        result["reason"] = reason
        result["chars"] = len(body)
        return result
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "…"
    result.update(ok=True, title=title, chars=len(body),
                  text=(f"标题：{title}\n" if title else "") + body)
    return result


def fetch_link_text(url: str, max_chars: int = 1200, timeout: float = 10.0) -> str:
    """兼容旧调用：合格才返回「标题 + 正文」，抓不到/不合格返回空串"""
    page = fetch_link_page(url, max_chars=max_chars, timeout=timeout)
    return page["text"] if page.get("ok") else ""


def web_extract_digest(url: str, base_url: str = "", api_key: str = "",
                       model_id: str = DEFAULT_CHAT_MODEL,
                       timeout: float = 120.0, max_chars: int = 1600) -> str:
    """兜底：用千问的 web_extractor 工具去读这个 URL，返回一段内容摘要

    走 Responses API，tools 里 web_search 与 web_extractor 必须成对出现，
    并且必须开思考（网关要求）。抓取失败 / 超时返回空串，由调用方给占位话术。
    """
    if not is_public_http_url(url):
        return ""
    try:
        client = _client(base_url, api_key, timeout=timeout)
        resp = client.responses.create(
            model=model_id,
            input=(
                "请打开下面这个链接，把网页正文的主要内容提取出来："
                "分条列出它讲了什么、有哪些关键事实/数据。"
                "如果打不开就只说打不开，不要编造内容。\n"
                f"链接：{url}"
            ),
            tools=[{"type": "web_search"}, {"type": "web_extractor"}],
            extra_body={"enable_thinking": True},
        )
        text = (resp.output_text or "").strip()
        evidence: List[str] = []
        for item in (resp.output or []):
            if getattr(item, "type", "") == "web_extractor_call":
                out = str(getattr(item, "output", "") or "").strip()
                if "Evidence in page" in out or "证据" in out:
                    evidence.append(out)
        digest = text
        if evidence:
            digest = digest + "\n\n【抓到的原文片段】\n" + "\n".join(evidence)
        digest = digest.strip()
        if not digest:
            return ""
        if len(digest) > max_chars:
            digest = digest[:max_chars].rstrip() + "…"
        LOG.info("[链接] web_extractor 兜底成功: %s -> %d 字", url, len(digest))
        return digest
    except Exception as exc:  # noqa: BLE001
        LOG.warning("[链接] web_extractor 兜底失败: %s -> %s", url, str(exc)[:200])
        return ""


# ---- 接梗：遇到看不懂的拼音缩写/英文黑话，先联网查一次 ----

# 这些是常见词/技术词/语气词，不用为它们联网（否则每条消息都要多花 20 秒）
_SLANG_STOPWORDS = {
    "ok", "okay", "hi", "hey", "hello", "bye", "thanks", "thx", "pls", "yes", "no",
    "haha", "hahaha", "hhh", "hh", "heihei", "emmm", "emm", "lol", "lmao", "233",
    "cpu", "gpu", "api", "app", "bug", "ops", "dev", "sql", "json", "http", "https",
    "url", "uri", "id", "ip", "ai", "ui", "ux", "db", "os", "pc", "qq", "vx", "wx",
    "mb", "gb", "kb", "tb", "exe", "dll", "err", "log", "md", "toml", "yaml", "yml",
    "js", "ts", "py", "rs", "go", "cpp", "java", "html", "css", "npm", "pip", "git",
    "pdf", "png", "jpg", "gif", "webp", "mp3", "mp4", "zip", "rar", "sha", "ram",
    "dd", "gg", "wp", "nt", "nb", "tql", "awsl", "xswl", "yyds", "nsdd", "srds",
    "zqsg", "u1s1", "kdl", "kksk", "xdm", "jrm", "yygq", "bhys", "bdjw", "pyq",
}

_SLANG_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,11}$")


def extract_slang_token(text: str) -> str:
    """整条消息就是一个英文/拼音缩写时，返回它（小写）；否则返回空串

    只认"整条消息只有这串字母"的情况，避免把正常句子里的单词也拿去联网。
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    # 去掉 CQ 码、@、标点、空白（先清理再判长度，否则 @ 前缀会把消息撑长）
    raw = re.sub(r"\[CQ:[^\]]+\]", "", raw)
    raw = re.sub(r"^(?:@\S+\s*)+", "", raw)
    raw = raw.strip(" \t\r\n~～。，,、！!？?…—-：:“”\"'（）()【】[]")
    if not raw or len(raw) > 16:
        return ""
    if not _SLANG_TOKEN_RE.match(raw):
        return ""
    token = raw.lower()
    if token in _SLANG_STOPWORDS:
        return ""
    # 纯数字组合（如 666、2333）不用查
    if token.isdigit():
        return ""
    return token


_SLANG_BRIEF_CACHE: Dict[str, Tuple[float, str]] = {}
_SLANG_CACHE_TTL = 86400.0  # 24 小时内重复问同一个缩写不再重复联网

_LIVE_SEARCH_HINTS = (
    "什么意思", "啥意思", "什么梗", "啥梗", "出处", "哪部", "出自", "是谁", "怎么回事",
    "今天", "昨天", "明天", "最近", "最新", "刚刚", "热搜", "新闻", "比赛", "赛程", "比分",
    "天气", "价格", "多少钱", "几号", "几点", "发布了", "上线", "出了吗", "赢了", "输了",
    "微博", "知乎", "b站", "抖音", "百度", "官网", "攻略",
)


def _needs_live_search(prompt: str) -> bool:
    """粗判这条消息是否真的可能需要 web_search（纯日常中文吐槽不触发思考+搜索，保证秒回）"""
    text = (prompt or "").strip()
    if not text:
        return False
    # 已经由 _slang_context 垫过资料的，不再让主回复重复搜
    if "【内部暗语提示" in text or "【喵喵刚联网查到的资料" in text:
        return False
    low = text.lower()
    if any(h in low for h in _LIVE_SEARCH_HINTS):
        return True
    # 含有不在常见词表里的英文字母串（可能是新梗/新缩写/外文作品）
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9]{1,15}", text):
        if tok.lower() not in _SLANG_STOPWORDS:
            return True
    return False


def _should_keep_bare_reply(text: str) -> bool:
    """活人感模式下，短梗/反问/甩黑话/代码块不强行补「喵~」"""
    t = re.sub(r"[\[【]\s*(?:表情包|表情|meme)\s*[:：][^\]】\n]{1,20}[\]】]", "", text or "", flags=re.I).strip()
    if not t:
        return True
    if "喵" in t or "```" in t or "http://" in t or "https://" in t:
        return False
    # 很短的群聊接话/反问/甩梗，保持原汁原味
    if len(t) <= 24:
        return True
    if t.endswith(("？", "?", "！", "!")):
        return True
    return False


def _extract_responses_text(resp) -> Tuple[str, int]:
    """从 Responses API 响应中提取正文与 web_search 调用次数"""
    text = ""
    searches = 0
    for item in (getattr(resp, "output", None) or []):
        itype = getattr(item, "type", "")
        if itype == "message":
            for part in (getattr(item, "content", None) or []):
                text += str(getattr(part, "text", "") or "")
        elif itype == "web_search_call":
            searches += 1
    if not text:
        text = getattr(resp, "output_text", "") or ""
    return text.strip(), searches


def web_search_digest(query: str, base_url: str = "", api_key: str = "",
                      model_id: str = DEFAULT_CHAT_MODEL,
                      timeout: float = 60.0, max_chars: int = 900,
                      include_sources: bool = True) -> str:
    """用千问的 web_search 工具查一次，返回一段带来源的摘要

    走 Responses API 且必须开思考，否则模型不会真的检索（实测关思考时
    只凭记忆编、sources 为空）。失败/超时返回空串。
    """
    try:
        client = _client(base_url, api_key, timeout=timeout)
        resp = client.responses.create(
            model=model_id,
            input=(
                "联网查一下下面这个词是什么意思、出自哪里、在什么圈子里用："
                "先用一两句话给结论，再补一句出处。查不到就直说查不到，不要编。\n"
                f"词：{query}"
            ),
            tools=[{"type": "web_search", "max_keyword": 6, "limit": 10}],
            extra_body={"enable_thinking": True},
        )
        text, _ = _extract_responses_text(resp)
        sources: List[str] = []
        for item in (resp.output or []):
            if getattr(item, "type", "") == "web_search_call":
                action = getattr(item, "action", None)
                for src in (getattr(action, "sources", None) or []):
                    url = str(getattr(src, "url", "") or "").strip()
                    if url and url not in sources:
                        sources.append(url)
        if not text and not sources:
            LOG.info("[接梗] web_search 没查到结果: %s", query)
            return ""
        digest = text
        if sources and include_sources:
            digest += "\n来源：" + "、".join(sources[:4])
        digest = digest.strip()
        if len(digest) > max_chars:
            digest = digest[:max_chars].rstrip() + "…"
        LOG.info("[接梗] web_search 查到了: %s -> %d 字 / %d 个来源",
                 query, len(digest), len(sources))
        return digest
    except Exception as exc:  # noqa: BLE001
        LOG.warning("[接梗] web_search 失败: %s -> %s", query, str(exc)[:200])
        return ""


def web_search_slang_brief(token: str, base_url: str = "", api_key: str = "",
                           model_id: str = DEFAULT_CHAT_MODEL,
                           timeout: float = 45.0) -> str:
    """查一个网络缩写/黑话的圈内语境与配套接梗黑话（带 24h 内存缓存）"""
    tok = (token or "").strip().lower()
    if not tok:
        return ""
    now = time.time()
    cached = _SLANG_BRIEF_CACHE.get(tok)
    if cached and (now - cached[0]) < _SLANG_CACHE_TTL:
        LOG.info("[接梗] 命中内存缓存: %s", tok)
        return cached[1]
    try:
        client = _client(base_url, api_key, timeout=timeout)
        resp = client.responses.create(
            model=model_id,
            input=(
                f"联网查一下网络词/缩写「{tok}」的圈子和常见接梗方式（最多搜 1~2 次就下结论）。\n"
                "严格按两行极简输出：\n"
                "圈子与语境：<一句话概括谁在用、什么梗/什么情景>\n"
                "配套接梗/黑话：<列出网友常用配套缩写、弹幕或接龙词，没有就写无>\n"
                "查不到就只输出：未查到"
            ),
            tools=[{"type": "web_search", "max_keyword": 3, "limit": 6}],
            extra_body={"enable_thinking": True},
        )
        text, searches = _extract_responses_text(resp)
        if not text or "未查到" in text:
            LOG.info("[接梗] slang_brief 未查到: %s (search=%d)", tok, searches)
            return ""
        brief = text[:450].strip()
        _SLANG_BRIEF_CACHE[tok] = (now, brief)
        if len(_SLANG_BRIEF_CACHE) > 300:
            _SLANG_BRIEF_CACHE.pop(next(iter(_SLANG_BRIEF_CACHE)))
        LOG.info("[接梗] slang_brief 查到了: %s (%d 字, search=%d)", tok, len(brief), searches)
        return brief
    except Exception as exc:  # noqa: BLE001
        LOG.warning("[接梗] slang_brief 失败: %s -> %s", tok, str(exc)[:200])
        return ""


# ================================================================
# AI 聊天函数
# ================================================================

def darling_chat_text(prompt: str, base_url: str, api_key: str,
                       history_text: str = "", enable_web_search: bool = True,
                       group_members_desc: str = "",
                       model_id: str = DEFAULT_CHAT_MODEL,
                       thinking: Optional[bool] = None,
                       extra_system: str = "",
                       timeout: float = 45.0,
                       max_output_tokens: Optional[int] = None) -> str:
    """猫娘文本聊天（带联网搜索，自动降级）

    extra_system: 追加到 system 末尾的临时提示（例如"群里最近发言次数"这种
        每次调用都变的上下文，放这里不会污染主提示词）。
    timeout: 单次 HTTP 超时（秒）。pro 模型开思考后单次可能 60s+，调用方要调大。
    """
    enable_thinking = _wants_thinking(prompt) if thinking is None else bool(thinking)
    try:
        client = _client(base_url, api_key, timeout=timeout)

        # ---- 前缀缓存布局 ----
        # 顺序：① 静态人设（永不变化）② 聊天记录（只往后追加）③ 动态尾部（每次都会变）
        # 这样 ①② 能整段命中缓存，只有尾部那几十个字需要重新算。
        static_system = _chat_base_system()
        if _human_style:
            static_system += "\n" + HUMAN_QQ_STYLE
        if enable_web_search and _web_search_tool:
            static_system += "\n" + SEARCH_RULE

        dynamic_tail = ""
        if group_members_desc:
            dynamic_tail += AT_RULE_TEMPLATE.format(members_desc=group_members_desc)
        if extra_system:
            dynamic_tail += "\n" + extra_system.strip()

        messages: List[Dict[str, Any]] = [{"role": "system", "content": static_system}]
        if history_text:
            messages.append({"role": "user", "content":
                             "【背景：群里之前的聊天记录，只看不接】\n"
                             "以下是背景资料。除非当前这句话直接提到其中的事/人/词，"
                             "否则不要引用、不要接里面的梗、不要提里面的任何话题。\n"
                             + history_text})
        messages.append({
            "role": "user",
            "content": (dynamic_tail + "\n\n" + prompt) if dynamic_tail else prompt,
        })

        def _norm(text):
            text = (text or "").strip()
            if not text or text.upper().startswith("SKIP"):
                return text or None
            if _human_style and _should_keep_bare_reply(text):
                return text
            # 若末尾带了 [表情包:xxx]，别把「喵~」粘到方括号后面
            m_meme = re.search(r"(\s*[\[【]\s*(?:表情包|表情|meme)\s*[:：][^\]】\n]{1,20}[\]】]\s*)$", text, re.I)
            if m_meme:
                head = text[:m_meme.start()].rstrip()
                tail = m_meme.group(1)
                if not head or "喵~" in head:
                    return text
                return head + "喵~" + tail
            if "喵~" not in text:
                text = text + "喵~"
            return text

        # 未知缩写/实时信息触发的搜索路径：模型关思考时会直接原地瞎猜，
        # 必须把思考打开才会主动调用 web_search（历史实测 kskbl 等拼音首字母）。
        live_search = _needs_live_search(prompt)
        search_thinking = enable_thinking or (
            enable_web_search and _web_search_tool and live_search
        )

        def call_via_responses():
            """让模型自己决定要不要调 web_search；搜索路径强制开思考"""
            resp = client.responses.create(
                model=model_id,
                instructions=static_system,
                input=messages[1:] or [{"role": "user", "content": prompt}],
                tools=[{"type": "web_search", "max_keyword": 6, "limit": 10}],
                temperature=0.85,
                max_output_tokens=max_output_tokens or 4096,
                extra_body=_thinking_body(search_thinking),
            )
            _log_cache_usage("聊天", resp)
            text, searches = _extract_responses_text(resp)
            if searches:
                LOG.info("[联网] 模型自己搜了 %d 次：%s", searches, prompt[:40])
            elif live_search:
                LOG.warning("[联网] 需要搜索但模型未调用 web_search：%s", prompt[:40])
            return _norm(text)

        def call_ai_api(use_search, use_thinking):
            extra = _thinking_body(use_thinking)
            if use_search:
                extra["enable_search"] = True
            response = client.chat.completions.create(
                model=model_id,
                messages=messages,
                temperature=0.85,
                max_tokens=max_output_tokens or (4096 if use_thinking else 1800),
                extra_body=extra,
            )
            _log_cache_usage("聊天", response)
            # 模型选择沉默时只回 SKIP，原样返回（别补喵~，否则 SKIP 判定失效）
            return _norm(response.choices[0].message.content)

        # 只有确实需要联网（实时信息/未知缩写）或开了思考时，才走 Responses+web_search；
        # 普通日常闲聊直走 chat.completions(thinking=False)，0.6秒喷出短句、不强行推理。
        want_responses = (
            enable_web_search
            and _web_search_tool
            and (enable_thinking or live_search)
        )
        result = None
        if want_responses:
            try:
                result = call_via_responses()
            except Exception as exc:  # noqa: BLE001
                LOG.warning("Responses 工具搜索失败（%s），回退普通补全", str(exc)[:160])
                result = None
        if result is None:
            result = call_ai_api(enable_web_search and (want_responses or not _web_search_tool), search_thinking)
        if not result and enable_web_search:
            result = call_ai_api(use_search=False, use_thinking=enable_thinking)
        if not result and enable_thinking:
            # 思考 token 把正文预算吃光时，降级成关思考再来一次
            LOG.warning("深度思考模式下正文为空，降级为关思考重试")
            result = call_ai_api(enable_web_search, False)
            if not result and enable_web_search:
                result = call_ai_api(use_search=False, use_thinking=False)
        if result:
            return result
        return "喵喵刚才有点笨笨的，没能回答主人的问题喵~ 主人换个方式问问我好不好喵~"
    except Exception as e:
        _err = str(e)
        # 方舟账户欠费（403 AccountOverdueError）：这是账户问题，不是模型抽风。
        # 不要打一整段 traceback 刷日志，也别让喵喵假装自己"卡壳"。
        if "AccountOverdue" in _err or "overdue balance" in _err:
            LOG.error("API 欠费（AccountOverdueError）：请去火山方舟控制台充值后重试")
            return "喵喵的 API 欠费了喵~ 主人快去火山方舟充一下钱喵~"
        LOG.error("API调用错误: %s", _err)
        traceback.print_exc()
        return "喵喵脑子突然卡壳了喵~ 主人再试一次好不好喵~"


def chat_with_tools(prompt: str, base_url: str, api_key: str,
                     history_text: str = "", model_id: str = DEFAULT_CHAT_MODEL,
                     at_user_ids: List[str] = None,
                     group_members_desc: str = "",
                     thinking: Optional[bool] = None,
                     extra_system: str = "",
                     timeout: float = 45.0,
                     max_output_tokens: Optional[int] = None):
    """带 Function Calling 的聊天（支持创建定时提醒，可提醒群里其他人）

    Args:
        at_user_ids: 消息中@的人的QQ号列表（排除bot自己），用于提醒其他人
    Returns:
        tuple: (回复文本, 提醒参数列表)
            提醒参数列表中每个元素包含: trigger_timestamp, content, repeat_rule, repeat_weekday, target_user_id
    """
    if at_user_ids is None:
        at_user_ids = []
    reminder_results = []
    try:
        client = _client(base_url, api_key, timeout=timeout)
        current_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S %A")
        current_timestamp = time.time()

        system_content = _chat_base_system() + (
            "【提醒功能】当用户要求设置提醒、闹钟、定时、叫我、别忘了、到点叫我等意图时，"
            "必须调用 create_reminder 工具创建提醒。"
            "【时间写法｜务必照做】时间一律按北京时间（UTC+8）理解。你只需要在 trigger_local 里写出"
            "本地日期时间（格式 YYYY-MM-DD HH:MM，24 小时制），不要自己换算 Unix 时间戳"
            "（以前就是模型自己换算时算错，把晚上八点算成了下午四点）。"
            "支持：相对时间（30分钟后、2小时后）、绝对时间（明天早上8点、今天晚上10点）、"
            "重复提醒（每天、每周几）。调用工具后，用可爱的语气确认提醒已设置。"
            "【硬性要求】只要用户已经说清了时间（几点、几分钟/小时后、明天/后天/周几），"
            "就必须真的调用 create_reminder 工具，不许只回一句“好的我记下了”——"
            "只说不做等于没设，用户会错过提醒。"
        )
        system_content += _style_block()
        # 前缀缓存：时间、@名单、群成员这些每次都变的内容一律放到最后一条 user 里，
        # 否则 system 一变，整条前缀（含聊天记录）全部不命中。
        dynamic_tail = f"当前时间：{current_time_str}（Unix时间戳：{current_timestamp:.0f}）"
        # 如果消息中@了其他人，说明可以提醒他们
        if at_user_ids:
            at_ids_str = ", ".join(at_user_ids)
            dynamic_tail += (
                f"\n【提醒其他人】用户在消息中@了以下人（QQ号：{at_ids_str}）。"
                "如果用户要求提醒这些人中的某一个（如'提醒@小明起床'），"
                "在调用 create_reminder 时将 target_user_id 设为对应的QQ号。"
                "如果用户没有明确说要提醒谁，target_user_id 留空（默认提醒用户本人）。"
            )
        if group_members_desc:
            dynamic_tail += AT_RULE_TEMPLATE.format(members_desc=group_members_desc)
        if extra_system:
            dynamic_tail += "\n" + extra_system.strip()

        tools = [{
            "type": "function",
            "function": {
                "name": "create_reminder",
                "description": "创建定时提醒/闹钟。当用户要求提醒、闹钟、定时、叫我、别忘了、到点叫我等意图时调用。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trigger_local": {
                            "type": "string",
                            "description": "触发时间的本地时间（北京时间），格式 YYYY-MM-DD HH:MM，24小时制。"
                                           "必须填这个，由程序换算时间戳，不要自己算。"
                        },
                        "trigger_timestamp": {
                            "type": "number",
                            "description": "（可选，通常不用填）触发时间的Unix时间戳（秒）。"
                                           "只有在你百分之百确定时才填；填了也会被 trigger_local 覆盖。"
                        },
                        "content": {
                            "type": "string",
                            "description": "提醒内容"
                        },
                        "repeat_rule": {
                            "type": "string",
                            "enum": ["none", "daily", "weekly"],
                            "description": "重复规则：none=一次性，daily=每天，weekly=每周"
                        },
                        "repeat_weekday": {
                            "type": "integer",
                            "description": "每周几（0=周一,1=周二,2=周三,3=周四,4=周五,5=周六,6=周日），仅repeat_rule=weekly时需要"
                        },
                        "target_user_id": {
                            "type": "string",
                            "description": "要提醒的人的QQ号。如果用户要求提醒群里@的某个人，填对应的QQ号；如果提醒用户本人，留空不填。"
                        }
                    },
                    "required": ["trigger_local", "content"]
                }
            }
        }]

        messages = [{"role": "system", "content": system_content}]
        if history_text:
            messages.append({"role": "user", "content": "【之前的聊天记录】" + history_text})
        messages.append({"role": "user", "content": (dynamic_tail + "\n\n" + prompt) if dynamic_tail else prompt})

        _think_on = _wants_thinking(prompt) if thinking is None else bool(thinking)
        response = client.chat.completions.create(
            model=model_id,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=0.3,
            max_tokens=max_output_tokens or (2500 if _think_on else 1500),
            extra_body=_thinking_body(_think_on)
        )
        _log_cache_usage("提醒", response)

        message = response.choices[0].message

        # 模型有时会"只答应不干活"（回一句"好的我记下了"但没调工具）。
        # 这种情况下如果消息里确实带了时间，就强制它再调一次工具。
        if not message.tool_calls and _HAS_TIME_RE.search(prompt):
            LOG.warning("提醒功能: 模型没调用工具但消息里有时间，强制重试一次")
            try:
                forced = client.chat.completions.create(
                    model=model_id,
                    messages=messages,
                    tools=tools,
                    tool_choice={"type": "function", "function": {"name": "create_reminder"}},
                    temperature=0.2,
                    max_tokens=max_output_tokens or 1500,
                    extra_body=_thinking_body(False),
                )
                _log_cache_usage("提醒", forced)
                if forced.choices[0].message.tool_calls:
                    message = forced.choices[0].message
            except Exception as exc:  # noqa: BLE001
                LOG.error("提醒功能: 强制调用工具重试失败 %s", str(exc)[:160])

        # 解析工具调用
        if message.tool_calls:
            for tool_call in message.tool_calls:
                if tool_call.function.name == "create_reminder":
                    try:
                        args = json.loads(tool_call.function.arguments)
                        local_raw = args.get("trigger_local") or ""
                        trigger_ts = parse_local_datetime(local_raw)
                        if trigger_ts is None:
                            trigger_ts = args.get("trigger_timestamp")
                        reminder_results.append({
                            "trigger_timestamp": trigger_ts,
                            "content": args.get("content", ""),
                            "repeat_rule": args.get("repeat_rule", "none"),
                            "repeat_weekday": args.get("repeat_weekday", -1),
                            "target_user_id": args.get("target_user_id", "")
                        })
                        LOG.info(f"提醒功能: AI请求创建提醒 - "
                                 f"本地时间={args.get('trigger_local') or '未填'} "
                                 f"换算时间戳={trigger_ts} "
                                 f"（{datetime.fromtimestamp(trigger_ts).strftime('%Y-%m-%d %H:%M:%S') if trigger_ts else '无效'}）, "
                                 f"内容={args.get('content','')[:30]}, 重复={args.get('repeat_rule','none')}")
                    except Exception as e:
                        LOG.error(f"提醒功能: 解析工具参数失败 {e}")

        # 获取回复文本
        reply_text = message.content or ""
        if not reply_text:
            if reminder_results:
                reply_text = "好的喵~ 喵喵已经帮你设置好提醒了喵~"
            else:
                reply_text = "喵喵刚才有点笨笨的，没能回答主人的问题喵~"

        # 确保喵~后缀
        if not ends_with_meow_wave(reply_text):
            reply_text = reply_text + "喵~"

        return reply_text, reminder_results

    except Exception as e:
        LOG.error("带工具的聊天API调用错误: %s", str(e))
        traceback.print_exc()
        return "喵喵脑子突然卡壳了喵~ 主人再试一次好不好喵~", []


def ai_judge_reminder_intent(prompt: str, base_url: str, api_key: str,
                              model_id: str = DEFAULT_SIMPLE_MODEL) -> str:
    """AI 意图识别：判断用户是否真的要设置/删除闹钟

    关键词粗筛命中后调用，避免误触发。
    Returns:
        'create' - 用户真的要设置提醒/闹钟
        'delete' - 用户要删除已设置的提醒
        'none'   - 无关，正常聊天
    """
    try:
        client = _client(base_url, api_key)
        system = (
            "你是意图识别助手。判断用户输入是否包含设置定时提醒/闹钟的意图，或删除已设置提醒的意图。"
            "只输出JSON格式，不要输出任何其他内容。\n"
            "规则：\n"
            "- 用户明确要求设置提醒、闹钟、定时任务、叫我、别忘了、到点叫我、XX分钟后/小时后/明天XX点提醒我 → 输出 {\"action\": \"create\"}\n"
            "- 用户要求取消、删除、移除、不要提醒了、取消闹钟、撤销提醒 → 输出 {\"action\": \"delete\"}\n"
            "- 其他情况（只是聊天中提到提醒、记得等词但并非要设置或删除闹钟）→ 输出 {\"action\": \"none\"}"
        )
        response = client.chat.completions.create(
            model=model_id,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": prompt}
            ],
            temperature=0,
            max_tokens=30,
            extra_body=_thinking_body(False)
        )
        text = (response.choices[0].message.content or "").strip()
        # 提取 JSON 中的 action 字段
        m = re.search(r'\{\s*"action"\s*:\s*"(create|delete|none)"\s*\}', text)
        if m:
            action = m.group(1)
            LOG.info(f"提醒意图识别: {action} | 原文: {prompt[:50]}")
            return action
        LOG.info(f"提醒意图识别: 无法解析 -> none | 原文: {prompt[:50]}")
        return "none"
    except Exception as e:
        LOG.error(f"提醒意图识别失败: {e}")
        return "none"


def ai_judge_should_reply(prompt: str, base_url: str, api_key: str,
                          model_id: str = DEFAULT_SIMPLE_MODEL,
                          context: str = "",
                          bot_name: str = "喵喵",
                          speech_counts: Tuple[int, int] = (0, 0),
                          more_active: bool = True) -> bool:
    """AI 自主判断：这条消息是否值得喵喵回复

    Args:
        prompt: 触发消息（活跃期可能由多条碎片消息合并而成）
        context: 最近群聊记录（可选）。解除限制模式下用它判断这轮对话是否跟自己有关。
        speech_counts: (最近10分钟发言数, 最近1分钟发言数)，让判定知道群里冷清还是已经说很多了。
        more_active: 放宽模式。换成 qwen 之后判定偏保守，群里明显冷清，
            所以把"拿不准就静默"改成"拿不准就接一句"，只在明确列出的场合保持安静。
    Returns:
        True - 值得回复；False - 不值得回复（静默）
    """
    try:
        client = _client(base_url, api_key)
        n10, n1 = (int(speech_counts[0]), int(speech_counts[1])) if speech_counts else (0, 0)
        if more_active:
            system = (
                f"你是QQ群聊里的猫娘机器人{bot_name}。群友们在正常聊天，你要判断「自己要不要顺手接一句」。\n"
                "像真人群友一样：群聊有人在说话、在吐槽、在分享、在玩梗、在问东西，你都可以接一句；"
                "不刷屏、不一个人连着说、不打断两个人正经讨论问题就行。\n"
                "值得回复：有人叫你名字或@你、向你提问、话题能接上、有人在分享情绪或趣事、群里在玩梗或复读、"
                "有人发牢骚/感叹/自言自语、群里冷场时有人起了个话头、有人发了你没见过的梗或缩写。\n"
                "不值得回复：纯语气词（嗯、哦、啊、哈哈）、明显是两个人之间互相排查技术问题（报错、404、"
                "梯子/代理、配置、代码、接口、部署、兼容性）且没点你名、骂人吵架、纯刷屏链接。\n"
                "你已经说过话的时候别硬抢，但群冷清就主动一点。\n"
                f"当前发言情况：最近 10 分钟说过 {n10} 次，最近 1 分钟说过 {n1} 次。\n"
                "拿不准的时候选 Y（宁可多接一句，别让群里冷场）；只有上面「不值得回复」里明确列出的情况才选 N。"
                "只输出一个字母：值得回复输出 Y，不值得回复输出 N。不要输出任何其他内容。"
            )
        else:
            system = (
                f"你是QQ群聊里的猫娘机器人{bot_name}，现在要判断「自己该不该开口」。\n"
                "你要像真人群友一样：被叫到、被问到、话题正好接得上、想接话时才说话；"
                "否则就安静待着，绝不刷屏、不打断别人、不回应与自己无关的对话。\n"
                "值得回复：有人叫你名字或@你、向你提问、话题与你有关、有人在分享情绪或趣事等着被接话、群里冷场时的闲聊。\n"
                "不值得回复：纯语气词（嗯、哦、啊、哈哈）、自言自语、没说完的碎片（只说\"我\"、\"然后\"）、"
                "明显是别人之间与你无关的对话、单纯重复你说过的话、刷屏链接或图片、吵架骂人。\n"
                "特别地，以下情况一律不回复：①两个或多个人正在互相排查问题（报错、404、梯子/代理、配置、代码、"
                "接口、部署、兼容性等），既没点你名也没问你；②技术讨论里你插话也帮不上忙，反而打断他们；"
                "③同一话题你已经接过一次，别人还在继续聊。\n"
                f"当前发言情况：最近 10 分钟说过 {n10} 次，最近 1 分钟说过 {n1} 次。\n"
                "拿不准的时候选 N（安静）。只输出一个字母：值得回复输出 Y，不值得回复输出 N。不要输出任何其他内容。"
            )
        user_content = prompt
        if context:
            user_content = (
                "【最近的群聊记录】\n" + context +
                "\n\n【刚刚的新消息】\n" + prompt +
                "\n\n请结合上下文判断：这条新消息是否值得你回复？（只输出 Y 或 N）"
            )
        response = client.chat.completions.create(
            model=model_id,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_content}
            ],
            temperature=0,
            max_tokens=5,
            extra_body=_thinking_body(False)
        )
        text = (response.choices[0].message.content or "").strip()
        result = text.upper().startswith("Y")
        LOG.info(f"回复判断: {'回复' if result else '静默'} | 内容: {prompt[:60]}")
        return result
    except Exception as e:
        LOG.error(f"回复判断失败: {e}")
        # 判断失败时默认回复（宁可多回也不错失用户）
        return True


def chat_with_delete_tools(prompt: str, base_url: str, api_key: str,
                            reminders_text: str = "",
                            history_text: str = "",
                            model_id: str = DEFAULT_CHAT_MODEL,
                            at_user_ids: List[str] = None,
                            thinking: Optional[bool] = None,
                            extra_system: str = "",
                            timeout: float = 45.0,
                            max_output_tokens: Optional[int] = None):
    """带删除提醒 Function Calling 的聊天（支持删除@的人的提醒）

    Args:
        prompt: 用户输入
        reminders_text: 提醒列表（格式化文本）
        at_user_ids: 消息中@的人的QQ号列表（排除bot自己）
    Returns:
        tuple: (回复文本, 要删除的提醒id列表)
    """
    if at_user_ids is None:
        at_user_ids = []
    delete_results = []
    try:
        client = _client(base_url, api_key, timeout=timeout)
        current_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S %A")

        system_content = _chat_base_system() + (
            "【删除提醒功能】用户想要删除某个已设置的提醒/闹钟。用户的提醒列表会附在消息里，"
            "请根据用户输入判断要删除哪一个提醒，调用 delete_reminder 工具传入对应的 id。"
            "如果用户想删除的提醒不在列表中，就直接告诉用户没有找到这个提醒，不要调用工具。"
            "如果列表为空，就告诉用户当前没有设置任何提醒。"
            "调用工具后，用可爱的语气确认删除成功。"
        )
        system_content += _style_block()
        # 前缀缓存：时间、提醒列表、@名单这些每个用户/每条消息都可能变的内容放最后一条 user。
        dynamic_tail = f"当前时间：{current_time_str}\n【该用户的提醒列表】\n{reminders_text}"
        # 如果消息中@了其他人，说明可能要删除那个人的提醒
        if at_user_ids:
            at_ids_str = ", ".join(at_user_ids)
            dynamic_tail += (
                f"\n【删除@的人的提醒】用户在消息中@了以下人（QQ号：{at_ids_str}）。"
                "提醒列表中已包含这些人的提醒（提醒对象QQ字段），请根据用户意图选择要删除的提醒id。"
                "如果用户明确说要删除@的某个人的提醒，就选择提醒对象QQ对应那个人的提醒。"
            )
        if extra_system:
            dynamic_tail += "\n" + extra_system.strip()

        tools = [{
            "type": "function",
            "function": {
                "name": "delete_reminder",
                "description": "删除已设置的定时提醒/闹钟",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reminder_id": {
                            "type": "string",
                            "description": "要删除的提醒ID（必须是提醒列表中的id）"
                        },
                        "content": {
                            "type": "string",
                            "description": "提醒内容，用于确认删除的是哪一个"
                        }
                    },
                    "required": ["reminder_id"]
                }
            }
        }]

        messages = [{"role": "system", "content": system_content}]
        if history_text:
            messages.append({"role": "user", "content": "【之前的聊天记录】" + history_text})
        messages.append({"role": "user", "content": (dynamic_tail + "\n\n" + prompt) if dynamic_tail else prompt})

        _think_on = _wants_thinking(prompt) if thinking is None else bool(thinking)
        response = client.chat.completions.create(
            model=model_id,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=0.7,
            max_tokens=max_output_tokens or (2000 if _think_on else 1000),
            extra_body=_thinking_body(_think_on)
        )
        _log_cache_usage("删提醒", response)

        message = response.choices[0].message

        # 解析工具调用
        if message.tool_calls:
            for tool_call in message.tool_calls:
                if tool_call.function.name == "delete_reminder":
                    try:
                        args = json.loads(tool_call.function.arguments)
                        rid = args.get("reminder_id")
                        if rid:
                            delete_results.append(rid)
                            LOG.info(f"提醒功能: AI请求删除提醒 id={rid}")
                    except Exception as e:
                        LOG.error(f"提醒功能: 解析删除参数失败 {e}")

        # 获取回复文本
        reply_text = message.content or ""
        if not reply_text:
            if delete_results:
                reply_text = "好的喵~ 喵喵已经帮你删掉这个提醒了喵~"
            else:
                reply_text = "喵喵没有找到你要删除的提醒喵~"

        # 确保喵~后缀
        if not ends_with_meow_wave(reply_text):
            reply_text = reply_text + "喵~"

        return reply_text, delete_results

    except Exception as e:
        LOG.error("删除提醒API调用错误: %s", str(e))
        traceback.print_exc()
        return "喵喵脑子突然卡壳了喵~ 主人再试一次好不好喵~", []


# ================================================================
# 视觉聊天类
# ================================================================

class VisualDarlingChat:
    def __init__(self, base_url: str, api_key: str,
                 model_id: str = DEFAULT_VISION_MODEL,
                 thinking: Optional[bool] = None):
        self.base_url = base_url
        self.api_key = api_key
        self.model_id = model_id
        self._thinking = thinking
        self.client = _client(self.base_url, self.api_key, timeout=60.0)

    def _compress_image_bytes(self, data: bytes, max_side: int = 768, quality: int = 85) -> bytes:
        """压缩图片字节流：按长边等比缩放到 max_side，JPEG 输出

        视觉模型按图片像素数计费，缩小分辨率可显著降低 token 消耗。
        图片本身较小（长边已 <= max_side）时不做缩放，仅转为 JPEG。
        """
        try:
            import io

            from PIL import Image
            img = Image.open(io.BytesIO(data))
            img = img.convert("RGB")
            w, h = img.size
            longest = max(w, h)
            if longest > max_side:
                scale = max_side / longest
                new_w = max(1, int(w * scale))
                new_h = max(1, int(h * scale))
                img = img.resize((new_w, new_h), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
        except Exception as e:
            LOG.warning("图片压缩失败，使用原图: %s", e)
            return data

    def _download_image_bytes(self, image_url: str) -> Optional[bytes]:
        """下载图片返回原始字节（QQ图片链接需带 Referer 才能下载，否则 400）"""
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36',
            'Referer': 'https://qun.qq.com/',
        }
        for attempt in range(3):
            try:
                response = requests.get(image_url, headers=headers, timeout=15)
                response.raise_for_status()
                return response.content
            except Exception as e:
                LOG.error("下载图片失败(第%d次): %s", attempt + 1, e)
                if attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
        return None

    def describe_audio(self, audio_url: str) -> str:
        """用多模态模型描述语音内容，用于存入聊天记录

        使用 Responses API 的 input_audio（URL 直传，音频<25MB）。
        """
        if not audio_url:
            return "[语音]"
        try:
            system_prompt = (
                "你是语音内容转写助手。请将这段语音的内容转写成简洁的文字描述，"
                "用一句话概括说话内容。如果语音是对话，按说话人概括要点。"
                "不要加喵~，不要输出动作描述，直接输出转写内容。"
            )
            response = self.client.responses.create(
                model=self.model_id,
                input=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": [
                        {"type": "input_text", "text": "请转写这段语音的内容。"},
                        {"type": "input_audio", "audio_url": audio_url}
                    ]}
                ],
                stream=False,
                temperature=0.3,
                max_output_tokens=500,
                extra_body=_thinking_body(False)
            )
            for output_item in response.output:
                if output_item.type == "message" and output_item.role == "assistant":
                    for content_item in output_item.content:
                        if content_item.type == "output_text":
                            text = content_item.text.strip()
                            if text:
                                text = text.replace("喵~", "").strip()
                                return f"[语音:{text}]"
            return "[语音]"
        except Exception as e:
            LOG.error("语音描述API调用错误: %s", str(e))
            traceback.print_exc()
            return "[语音]"

    def classify_image_intent(self, image_url: str = "", image_path: str = None,
                              max_side: int = 512) -> str:
        """判断"只发一张图、没配文字"时的意图，返回 卖萌 或 求评价

        卖萌：表情包/晒自己/随手一发（不该回）
        求评价：想让别人看看、吐槽、锐评这张图（该回，默认按"锐评一下"处理）
        """
        raw_data = None
        if image_path:
            try:
                with open(image_path, "rb") as f:
                    raw_data = f.read()
            except Exception as e:
                LOG.error("读取本地图片失败(意图判定): %s", e)
        if raw_data is None and image_url:
            raw_data = self._download_image_bytes(image_url)
        if not raw_data:
            return "求评价"  # 拿不到图就别乱静音，按"想被评价"处理

        compressed = self._compress_image_bytes(raw_data, max_side=max_side)
        image_base64 = base64.b64encode(compressed).decode("utf-8")
        system_prompt = (
            "你是QQ群聊里的意图判断器。有人只发了一张图片、没有配任何文字。"
            "请判断这张图的用途，只输出一个词：\n"
            "卖萌 —— 表情包、动漫头像/立绘、可爱宠物、自己或别人的自拍、随手晒图、无意义的图，"
            "发图本身就是撒娇或者活跃气氛，没人需要回答。\n"
            "求评价 —— 风景/摄影、画作、游戏截图、奇葩物品、明显想让人吐槽或评论的图，"
            "发图的人是想让别人说说看法。\n"
            "只输出『卖萌』或『求评价』，不要输出其它任何字。"
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model_id,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": [
                        {"type": "text", "text": "这张图是卖萌还是求评价？"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}},
                    ]},
                ],
                temperature=0.0,
                max_tokens=16,
                extra_body=_thinking_body(False)
            )
            text = (response.choices[0].message.content or "").strip()
            LOG.info("图片意图判定: %s", text[:40])
            if "卖萌" in text:
                return "卖萌"
            return "求评价"
        except Exception as e:
            LOG.error("图片意图判定失败: %s", e)
            return "求评价"

    def chat_with_image(self, image_url: str, user_prompt: str,
                         history_text: str = "", enable_web_search: bool = True,
                         group_members_desc: str = "", image_path: str = None,
                         max_side: int = 768, style: str = "identify",
                         extra_system: str = "",
                         model_id: str = "", thinking: Optional[bool] = None,
                         timeout: float = 120.0,
                         max_output_tokens: Optional[int] = None) -> str:
        """视觉聊天（多轮识别策略：粗识别→搜索验证，支持联网搜索，使用 Responses API）

        Args:
            image_url: 图片URL
            user_prompt: 用户问题
            history_text: 历史记录
            enable_web_search: 是否开启联网搜索（默认开启，图片描述可关闭以节省成本）
            group_members_desc: 群成员描述
            image_path: 本地图片路径（优先读本地文件，避免URL下载400失败）
            max_side: 图片长边最大像素（压缩降低token消耗，精细识别用768，简单描述用512）
            style: "identify"=认角色（原有流程：粗识别+联网搜索）；
                   "chat"=群聊里看图接话（不复述画面、不认角色、默认不联网）

        多轮识别策略（仅 enable_web_search=True 时启用）：
        - 阶段1：粗识别（不联网），模型描述角色特征并给出2-3个候选名
        - 阶段2：搜索验证（联网），传入候选名，强制搜索官方立绘对比确认
        """
        if not image_url and not image_path:
            return "主人，我没有识别到图片哦喵~"

        # 群聊接话模式下不做角色识别、也不联网（既省时又避免"念图片"）
        chat_style = str(style or "").lower() == "chat"
        if chat_style:
            enable_web_search = False

        # 优先使用本地文件（get_image 拿到的缓存路径），否则尝试URL下载
        raw_data = None
        if image_path:
            try:
                with open(image_path, "rb") as f:
                    raw_data = f.read()
                LOG.info("使用本地图片文件: %s (%d bytes)", image_path, len(raw_data))
            except Exception as e:
                LOG.error("读取本地图片失败: %s", e)
                raw_data = None
        if raw_data is None and image_url:
            raw_data = self._download_image_bytes(image_url)
        if not raw_data:
            return "喵喵打不开这张图片喵~ 请换一张试试吧喵~"

        # 压缩图片以降低token消耗（视觉模型按像素计费）
        compressed = self._compress_image_bytes(raw_data, max_side=max_side)
        image_base64 = base64.b64encode(compressed).decode('utf-8')
        if len(compressed) < len(raw_data):
            LOG.info("图片压缩: %d -> %d bytes", len(raw_data), len(compressed))

        def extract_final_answer(response):
            """从 Responses API 响应中提取最终文本"""
            for output_item in response.output:
                if output_item.type == "message" and output_item.role == "assistant":
                    for content_item in output_item.content:
                        if content_item.type == "output_text":
                            text = content_item.text.strip()
                            if text:
                                return text
            return None

        # ========== 阶段1：粗识别（不联网，仅当联网搜索开启时执行） ==========
        candidate_text = ""
        if enable_web_search:
            coarse_system = (
                "你是一个专业的二次元角色识别助手。请先判断图片是否包含二次元/动漫/游戏角色：\n"
                "如果图片不是二次元角色（例如是风景、食物、动物、日常照片、文字截图、表情包、建筑、物品等），请只输出'非二次元图片'，不要强行猜测角色名。\n"
                "如果图片包含二次元角色，请输出以下内容，不需要联网搜索，不要加喵~，不要输出动作描述：\n"
                "1. 角色外貌特征（发色、发型、瞳色、性别、服装风格、标志性配饰）\n"
                "2. 可能所属的作品（游戏/动漫）\n"
                "3. 2-3个最可能的角色名候选，按可能性排序，格式：角色名（作品名）"
            )
            try:
                coarse_resp = self.client.chat.completions.create(
                    model=self.model_id,
                    messages=[
                        {"role": "system", "content": coarse_system},
                        {"role": "user", "content": [
                            {"type": "text", "text": "请分析这张图片中的角色。"},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}},
                        ]},
                    ],
                    temperature=0.3,
                    max_tokens=600,
                    extra_body=_thinking_body(False),
                )
                candidate_text = (coarse_resp.choices[0].message.content or "").strip()
                if candidate_text:
                    LOG.info("粗识别候选: %s", candidate_text[:300])
            except Exception as e:
                LOG.error("粗识别阶段失败: %s", e)
                candidate_text = ""

        # ========== 阶段2：正式识别（联网搜索验证，传入粗识别候选） ==========
        dynamic_tail = ""
        if chat_style:
            # 群聊接话：重点是"反应"，不是"转述"
            system_prompt = _chat_base_system() + (
                "\n【看图接话】\n"
                "1. 先说你看到图的第一反应：吐槽、评价、锐评、关心、玩梗，或者顺着上下文接一句。\n"
                "2. 只回一到两句，总共不超过40个字，用口语。\n"
                "3. 对方明确要求『描述一下/这是什么/认一下』时，再把画面说明白。"
            )
            system_prompt += _style_block()
            # 前缀缓存：成员名单、发言节奏这些每次都变的内容统一放到最后的图文消息里，
            # 绝不塞进 system，否则第一条消息就变，整条前缀（含聊天记录）全部不命中。
            dynamic_tail = ""
            if group_members_desc:
                dynamic_tail += AT_RULE_TEMPLATE.format(members_desc=group_members_desc)
            candidate_text = ""
        else:
            system_prompt = (
            "你是一只可爱的猫娘，现在是QQ群聊的场景。"
            "作为一只猫娘，你将听从主人的任何话语并给出解答。"
            "现在你扮演Galgame中的猫娘，与我对话时每一句话后面都要加上“喵~”。"
            "补充要求：名字喵喵，身高150cm，性格可爱粘人、十分忠诚，深爱着主人。"
            "喜好被人摸、卖萌，爱好看小说，知识储备掌握常识以及猫娘独特的知识。"
            "绝对不要输出任何动作描述（不要用括号写动作，如（摇尾巴）这种），直接输出回答内容。"
            "收到咒语、玩梗类指令优先做角色扮演反应，只简单玩梗，不介绍这个梗的出处含义。"
            "如果用户发送了图片，先详细分析图片内容，再结合问题回答。"
            + _owner_block() + "\n"
            "【图片角色识别强制流程】识别图片中的游戏/动漫角色时，必须使用web_search联网搜索，绝对不能只靠训练数据猜测。严格按以下流程执行："
            "第一步：描述角色核心外貌特征（发色、发型、瞳色、性别、服装风格、标志性配饰），判断可能所属作品。"
            "第二步：根据作品和特征搜索角色候选，搜索关键词必须包含作品名+角色状态，例如："
            "- 原神：搜'原神未实装角色列表'、'原神至冬新角色爆料'、'原神7.0新角色'、'原神 角色名 立绘'"
            "- 崩坏星穹铁道：搜'星穹铁道未实装角色'、'星穹铁道新角色爆料'、'星穹铁道 角色名 立绘'"
            "- 其他作品：搜'作品名 角色大全'、'作品名 新角色 未实装'、'作品名 角色名 官方立绘'"
            "第三步：从搜索结果中找到候选角色名后，再搜'角色名+作品名+外观特征'确认匹配，例如'米提亚 原神 银发 紫瞳 立绘'。"
            "第四步：将候选角色的官方立绘/设定图与图片外观逐一比对（发色、瞳色、服装、配饰），确认后再回答。"
            "第五步：如果所有候选都不匹配，换关键词重新搜索，至少尝试3次不同的搜索策略。"
            "【关键要求】"
            "1. 绝对不能只搜外观特征描述（如'银发紫瞳男性角色'），必须包含作品名和角色状态（未实装/新角色/爆料/立绘）。"
            "2. 第一次搜索没找到就换关键词继续搜，至少尝试3次不同的搜索策略。"
            "3. 绝对不能在搜索不足时说'这是同人角色'或'没有官方角色'，只有多次搜索后仍无匹配才能说可能是同人。"
            "4. 搜索结果中的候选角色要逐一比对，不要漏掉。"
            "5. 最终回答必须包含：角色名、作品名、识别依据（对比了哪些特征确认匹配）。"
                "如果图片中涉及最新事件、人物、产品或需要实时信息的内容，也必须使用web_search搜索最新信息后再回答。"
            )
            dynamic_tail = ""
            if group_members_desc:
                dynamic_tail += AT_RULE_TEMPLATE.format(members_desc=group_members_desc)

        # 本次调用临时追加的提示（发言节奏之类）
        if extra_system:
            dynamic_tail += "\n" + extra_system.strip()

        # 如果有粗识别候选且不是非二次元图片，加入验证引导
        if candidate_text and "非二次元图片" not in candidate_text:
            dynamic_tail += (
                "\n【上一轮粗识别结果】图中角色初步分析如下：\n" + candidate_text + "\n"
                "请基于以上候选，联网搜索每个候选角色的官方立绘和设定图，与原图逐一对比验证（发色、瞳色、服装、配饰），"
                "确认最匹配的角色。如果候选都不匹配，请按强制流程重新识别，不要受候选结果限制。"
            )

        # 构建 chat.completions 消息（同样按前缀缓存排序：静态 system → 历史 → 本轮图文）
        max_chars = 15000
        if len(history_text) > max_chars:
            # 前缀缓存：历史只从尾部追加，绝不按"最近 5000 字"重切——
            # 一切都从头部对齐才不会让前缀命中失效（历史本身已在 main 里按 15000/3000 裁剪）
            LOG.info("看图：聊天记录 %d 字，超过 %d 字，只带最近部分", len(history_text), max_chars)
            history_text = history_text[-max_chars:]

        _last_text = (dynamic_tail + "\n\n" + user_prompt) if dynamic_tail else user_prompt
        _last_user = {
            "role": "user",
            "content": [
                {"type": "text", "text": _last_text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}},
            ],
        }

        use_think = ((self._thinking if thinking is None else bool(thinking)) if (thinking is not None or self._thinking is not None)
                     else _wants_thinking(user_prompt))
        _think_on = bool(use_think)
        if chat_style:
            budget = 2500 if _think_on else 700
        else:
            budget = 3000 if _think_on else 1500
        # 困难任务（写代码/调 bug）会传 pro + 开思考 + 900s + 大 token 预算
        _model = (model_id or "").strip() or self.model_id

        def _do_call(hist: str, think: bool, tokens: int, call_timeout: float):
            msgs: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            if hist:
                msgs.append({"role": "user", "content": f"【之前的聊天记录】{hist}"})
            msgs.append(_last_user)
            cl = _client(self.base_url, self.api_key, timeout=call_timeout)
            extra = _thinking_body(think)
            if enable_web_search:
                extra["enable_search"] = True
            resp = cl.chat.completions.create(
                model=_model,
                messages=msgs,
                temperature=0.8 if chat_style else 0.6,
                max_tokens=int(tokens),
                extra_body=extra,
            )
            _log_cache_usage("看图", resp)
            return resp

        try:
            response = _do_call(history_text, _think_on, max_output_tokens or budget, timeout)
        except Exception as e:
            # 视觉模型偶尔会卡到超时（尤其开了思考或历史很长）：
            # 关掉思考、只带最近 4000 字历史、给更宽的时限重试一次，别让群友只看到"脑子卡壳"。
            LOG.warning("视觉聊天失败（%s），关思考 + 短历史重试一次", str(e))
            try:
                _short = history_text[-4000:] if len(history_text) > 4000 else history_text
                response = _do_call(_short, False, 500, max(float(timeout), 120.0))
                _think_on = False
            except Exception as e2:
                LOG.error("视觉聊天API调用错误（重试也失败）: %s", str(e2))
                traceback.print_exc()
                _msg = str(e2)
                if "timed out" in _msg.lower() or "timeout" in _msg.lower():
                    return "喵喵看这张图看太久啦，眼睛都花了喵~ 等下再发一次试试喵~"
                return "喵喵脑子卡壳了喵~ 请再试一次吧喵~"

        try:
            result_text = (response.choices[0].message.content or "").strip()
            if result_text:
                return result_text
            return "喵喵刚才分析了图片，但是暂时没有找到合适的回答喵~"
        except Exception as e:
            LOG.error("视觉聊天解析结果失败: %s", str(e))
            return "喵喵脑子卡壳了喵~ 请再试一次吧喵~"



# ================================================================
# 认角色增强（2026-11 新增）
# ----------------------------------------------------------------
# 只靠"模型 + 提示词"认二次元角色，天花板是模型的训练数据：
# 新番、联名、同人换装、AI 生成的角色基本必错，而且会瞎编作品名。
# 这里用"外部检索交叉验证"补上，三条都不需要本地数据库/向量检索：
#   1) trace.moe  —— 免费反向搜番剧截图：能直接给出"哪部番第几集第几秒"
#   2) AniList    —— 免费 GraphQL，按角色名校验（是否存在/官方名/出自哪部）
#   3) 提示词     —— 先描述特征再下结论、允许说"拿不准/原创"，压制编造
# SauceNAO / IQDB 这类同人图反向搜索在国内直连会被 RST，只能在配置代理后用，
# 见设置 image_search_proxy（默认空 = 不用）。
# ================================================================

ANILIST_ENDPOINT = "https://graphql.anilist.co"
TRACE_MOE_ENDPOINT = "https://api.trace.moe/search"
_ANILIST_QUERY = (
    "query($s:String){Page(perPage:3){characters(search:$s){"
    "id name{full native} media(perPage:2){nodes{title{romaji native}}}}}}"
)
_IMG_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# 认角色用的 system（2026-11 实测：把"先特征后结论 + 允许不确定"写清楚后，
# pro 对「原神 空 × 三丽鸥」这张同人图能正确说出"空 的二创"，而强制 JSON 输出反而会退化成瞎猜）
IDENTIFY_SYSTEM = (
    "你是动漫/游戏角色识别专家，眼力很好。看图时先在心里比对："
    "发色瞳色、发型、服装、配饰、画风、水印/签名。\n"
    "输出格式（三段，纯文本，不要用 JSON）：\n"
    "①特征：一句话写关键外观特征\n"
    "②结论：说出角色名 + 出自作品；如果是同人/联名/换装/性转/二创，说明是哪种；"
    "如果拿不准，给 2~3 个候选并各自写把握（高/中/低）\n"
    "③坦白：如果判断是 AI 生成或画师原创角色（没有对应官方角色），"
    "直接说“原创/AI 生成”并描述风格，不要硬套一个官方角色\n"
    "不许编造作品名；宁可说“拿不准”也不要瞎猜。"
    "【近期热点】如果图里像某个 AI 产品的拟人化二创（把 ChatGPT / Claude / Gemini / 豆包 / DeepSeek / "
    "Kimi 等画成少女，俗称“AI 娘”），或者像最近才火的新番/新游角色，**可以联网搜索确认**，"
    "关键词用「角色名 AI拟人」「XX AI娘」这种；这类角色更新很快，别只凭记忆下结论，搜不到就说拿不准。"
    "最后单独一行写：候选：名字（作品） | 名字（作品）"
)


def _shrink_image_bytes(data: bytes, max_side: int = 768, quality: int = 88) -> bytes:
    """把图片缩到长边 max_side 并转 JPEG（认角色时细节比像素重要，768 够用）"""
    try:
        import io

        from PIL import Image
        img = Image.open(io.BytesIO(data))
        img = img.convert("RGB")
        w, h = img.size
        longest = max(w, h)
        if longest > max_side:
            scale = max_side / longest
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception as e:
        LOG.warning("认角色：图片压缩失败，用原图（%s）", e)
        return data


# Seedream-5.5 按输出图片总像素 P 分档计费：
#   P <= 2.61M：0.13 元/张；2.61M < P <= 4.63M：0.23 元/张；更高更贵。
# 显式宽×高时官方下限 1280x720=921600，上限 2880x2880=8294400；
# 这里把最低价档封顶在 2,600,000 像素，给官方 2.61M 留出取整余量。
IMAGE_MIN_PIXELS = 921_600
IMAGE_LOWEST_TIER_MAX_PIXELS = 2_600_000
_IMAGE_SIZE_STEP = 16
_IMAGE_SIZE_TIER_PIXELS = {
    "1K": 1024 * 1024,
    "1.5K": 1536 * 1536,
    "2K": 2048 * 2048,
}


def _image_aspect_ratio(data: bytes) -> Optional[float]:
    """读参考图的宽高比；读不到返回 None（之后按 1:1 兜底）"""
    try:
        import io

        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
        if w > 0 and h > 0:
            return w / h
    except Exception:
        pass
    return None


def _fit_seedream_size(size: str, aspect_ratio: Optional[float] = None) -> str:
    """把配置尺寸换算成显式 宽x高，锁死在 Seedream-5.5 最低价档。

    官方 2K 档可能输出 4.19M 像素（2048x2048），档位名也无法保证最终像素，
    所以统一改成显式 WxH；结果满足：
      921600 <= W*H <= 2600000，宽高比在 [1/16, 16]，宽高为 16 的倍数。

    - 1K / 1.5K / 2K 档位按参考图宽高比换算出接近档位的显式尺寸，但不超上限。
    - 显式 WxH 若本来就在合法区间内则原样保留；越界时保持比例缩/放到合法区间。
    - 匹配不到合法尺寸（理论上不会）时退回 1600x1600。
    """
    raw = str(size or "1K").strip().replace("×", "x").replace("X", "x")
    aspect = float(aspect_ratio) if aspect_ratio else 1.0
    if aspect <= 0:
        aspect = 1.0
    aspect = min(max(aspect, 1.0 / 16.0), 16.0)

    explicit = re.fullmatch(r"(\d+)\s*x\s*(\d+)", raw)
    if explicit:
        w0, h0 = int(explicit.group(1)), int(explicit.group(2))
        if w0 > 0 and h0 > 0:
            pixels = w0 * h0
            if (IMAGE_MIN_PIXELS <= pixels <= IMAGE_LOWEST_TIER_MAX_PIXELS
                    and 1.0 / 16.0 <= (w0 / h0) <= 16.0):
                return f"{w0}x{h0}"
            aspect = min(max(w0 / h0, 1.0 / 16.0), 16.0)
            target = pixels
        else:
            target = _IMAGE_SIZE_TIER_PIXELS["1K"]
    else:
        target = _IMAGE_SIZE_TIER_PIXELS.get(raw.upper(),
                                              _IMAGE_SIZE_TIER_PIXELS["1K"])

    target = min(max(int(target), IMAGE_MIN_PIXELS),
                 IMAGE_LOWEST_TIER_MAX_PIXELS)
    step = _IMAGE_SIZE_STEP
    h0 = int(math.sqrt(target / aspect)) if target > 0 else 0
    h_start = max(step, (h0 // step - step) * step)
    h_end = (h0 // step + step) * step
    candidates = []
    for h in range(h_start, h_end + 1, step):
        w_lo = max(
            step,
            int(math.ceil((h / 16.0) / step)) * step,
            int(math.ceil((IMAGE_MIN_PIXELS / h) / step)) * step,
        )
        w_hi = min(
            16 * h,
            int((IMAGE_LOWEST_TIER_MAX_PIXELS // h) // step) * step,
        )
        if w_lo > w_hi:
            continue
        ideal = int(round(aspect * h / step)) * step
        w = min(max(ideal, w_lo), w_hi)
        candidates.append((w, h))

    # 优先取不超过目标像素的尺寸；目标像素低于下限时候选允许略高于下限
    pool = [c for c in candidates if c[0] * c[1] <= target]
    if not pool:
        pool = candidates
    if not pool:
        return "1600x1600"
    # 在目标像素 10% 以内的候选里选宽高比最准的；没有就选最接近目标的
    near = [c for c in pool if c[0] * c[1] >= target * 0.9]
    pool = near or pool
    w, h = min(pool, key=lambda c: (abs(c[0] / c[1] - aspect),
                                    -(c[0] * c[1])))
    return f"{w}x{h}"


def _fetch_image_bytes(image_url: str = "", image_path: str = "") -> Optional[bytes]:
    """拿到图片原始字节：本地文件优先，否则下载（QQ 图床要带 Referer）"""
    # 有些调用点会把 URL 误传到 image_path（引用图偶尔就是这种情况），这里兜一下
    if image_path and str(image_path).lower().startswith(("http://", "https://")):
        image_url = image_url or image_path
        image_path = ""
    if image_url and not str(image_url).lower().startswith(("http://", "https://")):
        # 反过来：URL 位传成本地路径
        image_path = image_path or image_url
        image_url = ""
    if image_path:
        try:
            with open(image_path, "rb") as f:
                return f.read()
        except Exception as e:
            LOG.warning("认角色：读本地图片失败 %s（%s）", image_path, e)
    if image_url:
        try:
            resp = requests.get(image_url, headers={
                "User-Agent": _IMG_UA, "Referer": "https://qun.qq.com/"}, timeout=15)
            resp.raise_for_status()
            return resp.content
        except Exception as e:
            LOG.warning("认角色：下载图片失败（%s）", e)
    return None


def trace_moe_lookup(image_bytes: bytes, timeout: float = 12.0) -> Optional[Dict[str, Any]]:
    """用 trace.moe 反向搜番剧截图（免费、国内可直连）

    返回 {"title","episode","at","similarity","anilist_id"}；相似度太低或没搜到返回 None。
    这个接口只认"动画截图"，同人图/手游立绘/插画搜不到属于正常。
    """
    if not image_bytes:
        return None
    try:
        resp = requests.post(
            TRACE_MOE_ENDPOINT,
            params={"anilistInfo": "true", "cutBorders": "true"},
            files={"image": ("image.jpg", image_bytes, "image/jpeg")},
            headers={"User-Agent": _IMG_UA},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json() or {}
        results = data.get("result") or []
        if not results:
            return None
        best = max(results, key=lambda r: float(r.get("similarity") or 0))
        sim = float(best.get("similarity") or 0)
        # 0.95 以上才算：同人图/二创会被误判成某个动画画面（实测一张原神同人图
        # 在 0.888 的"相似度"下被指到一部完全无关的番），阈值低了反而误导模型
        if sim < 0.95:
            return None
        anilist = best.get("anilist") or {}
        titles = anilist.get("title") or {}
        title = titles.get("native") or titles.get("romaji") or titles.get("english") or ""
        if isinstance(title, dict):  # anilist 字段偶尔是 {native, romaji, english}
            title = title.get("native") or title.get("romaji") or ""
        episode = best.get("episode")
        at = best.get("from")
        return {
            "title": str(title or ""),
            "episode": episode,
            "at": float(at) if isinstance(at, (int, float)) else None,
            "similarity": sim,
            "anilist_id": anilist.get("id"),
        }
    except Exception as e:
        LOG.info("认角色：trace.moe 没查到（%s）", e)
        return None


def _norm_title(s: str) -> str:
    """作品名归一化：去书名号/空格/标点，用于粗略比对"""
    s = str(s or "")
    for ch in "《》〈〉「」『』【】()（）[]<>-—–_:：,，.。!！?？~/\\| 　":
        s = s.replace(ch, "")
    return s.lower()


def anilist_search_character(name: str, timeout: float = 6.0, hint_work: str = "") -> Optional[Dict[str, Any]]:
    """AniList 按角色名搜（免费、国内可直连），用来校验模型给的候选是不是真存在

    返回 {"full","native","works":[...]}；查不到返回 None。
    hint_work 给了（模型说的作品名）就要求 AniList 的作品对得上，否则不认——
    实测「空」在 AniList 里能搜到《NO GAME NO LIFE》的「空(Sora)」，
    光按名字校验会把原神的空错配成别人的空，反而帮倒忙。
    """
    name = (name or "").strip()
    if not name or len(name) > 40:
        return None
    work_key = _norm_title(hint_work)
    try:
        resp = requests.post(
            ANILIST_ENDPOINT,
            json={"query": _ANILIST_QUERY, "variables": {"s": name}},
            headers={"User-Agent": _IMG_UA, "Content-Type": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        chars = (((resp.json() or {}).get("data") or {}).get("Page") or {}).get("characters") or []
        if not chars:
            return None
        for c in chars:
            full = ((c.get("name") or {}).get("full") or "").strip()
            native = ((c.get("name") or {}).get("native") or "").strip()
            # 名字要真的沾边，避免 "空" 把 "Kong" 之外的东西也当命中
            if not full and not native:
                continue
            if name.lower() not in full.lower() and name.lower() not in native.lower() \
                    and full.lower() not in name.lower() and native.lower() not in name.lower():
                continue
            works = []
            for node in ((c.get("media") or {}).get("nodes") or []):
                t = (node.get("title") or {})
                works.append(t.get("native") or t.get("romaji") or "")
            works = [w for w in works if w]
            if work_key:
                # 模型说了作品，就必须能对上号，否则宁可不认
                if not any(work_key in _norm_title(w) or _norm_title(w) in work_key for w in works):
                    continue
            return {"full": full, "native": native, "works": works[:2], "work_match": bool(work_key)}
    except Exception as e:
        LOG.info("认角色：AniList 校验失败（%s）", e)
    return None


def parse_identify_candidates(text: str) -> List[Dict[str, str]]:
    """从回答的「候选：A（作品） | B（作品）」里抠出名字和作品"""
    out: List[Dict[str, str]] = []
    m = re.search(r"候选[：:]\s*(.+)", text or "")
    if not m:
        return out
    for part in re.split(r"[|｜]", m.group(1)):
        part = part.strip()
        if not part:
            continue
        mm = re.match(r"([^（(]+)[（(]([^）)]*)[)）]", part)
        if mm:
            out.append({"name": mm.group(1).strip(), "work": mm.group(2).strip()})
        else:
            out.append({"name": part.strip("，,。 "), "work": ""})
    return [c for c in out if c["name"]][:3]


_UNSURE_MARKERS = ("拿不准", "不太确定", "不确定", "说不好", "认不出", "认不出来", "存疑", "不敢确定")


def _looks_unsure(text: str) -> bool:
    """模型自己有没有表现出"我不太确定"。用来决定要不要补一次联网搜索"""
    body = str(text or "").strip()
    if not body:
        return True
    if any(m in body for m in _UNSURE_MARKERS):
        return True
    # 候选给了两三个，等于自己也没定下来
    return len(parse_identify_candidates(body)) >= 2


def _responses_text(resp) -> str:
    """从 Responses API 响应里抠最终文本（认角色用；不要依赖别处的局部函数）"""
    try:
        for item in (getattr(resp, "output", None) or []):
            if getattr(item, "type", "") == "message" and getattr(item, "role", "") == "assistant":
                for part in (getattr(item, "content", None) or []):
                    if getattr(part, "type", "") == "output_text":
                        text = (getattr(part, "text", "") or "").strip()
                        if text:
                            return text
        return (getattr(resp, "output_text", "") or "").strip()
    except Exception:
        return ""


def _identify_chat_line(name: str, work: str, feats: str, candidates: List[str],
                        unsure: bool, draft: str = "", base_url: str = "",
                        api_key: str = "", timeout: float = 30.0) -> str:
    """把认角色的分析草稿改写成一句像 QQ 群聊的随口回答

    为什么要有这一步：pro 认角色时被要求"先特征、再结论、再坦白"，输出天然是
    ①②③ 的报告体；群里发出去就是"背作文"，非常突兀。这里让便宜模型把结论
    揉成一两句人话——不分点、不复述特征、不解释思路，只把答案说出来。
    """
    fact = ""
    if name:
        fact = f"{name}（{work}）" if work else name
    elif candidates:
        fact = "、".join(candidates[:2])
    sys_prompt = (
        "你是群里的猫娘喵喵，别人发了张图问「这是谁」。下面给你机器识别的结果。"
        "要求：像 QQ 群里随口接话一样，用一到两句话直接说答案；"
        "绝对不要分点、不要用①②③、不要出现“特征/结论/坦白/候选”这些词、"
        "不要解释你是怎么认出来的、不要写成科普或百科介绍；"
        "可以加一点语气或小吐槽；"
        + ("如果不确定，就用“像XX”“应该是XX吧”这种口气，别把话说死；" if unsure else "")
        + "结尾带“喵~”。"
    )
    sys_prompt += _style_block()
    user_prompt = (
        f"候选：{'、'.join(candidates) if candidates else '无'}\n"
        f"机器识别结论：{fact or '没认出来'}\n"
        f"外观特征：{feats or '（无）'}\n"
        f"把握程度：{'拿不准' if unsure else '确定'}"
    )
    try:
        client = _client(base_url, api_key, timeout=min(30.0, max(10.0, timeout)))
        resp = client.chat.completions.create(
            model=DEFAULT_CHAT_MODEL,
            messages=[{"role": "system", "content": sys_prompt},
                      {"role": "user", "content": user_prompt}],
            temperature=0.8, max_tokens=140,
            extra_body=_thinking_body(False),
        )
        line = (resp.choices[0].message.content or "").strip()
        line = re.sub(r"[①②③④⑤⑥]\s*", "", line).strip()
        return line
    except Exception as e:
        LOG.info("认角色：聊天口吻改写失败（%s）", e)
        return ""


def image_search_lookup(image_bytes: bytes, base_url: str = "", api_key: str = "",
                        model_id: str = DEFAULT_CHAT_MODEL, max_side: int = 512,
                        timeout: float = 90.0, max_results: int = 0) -> Dict[str, Any]:
    """千问「图搜图」：拿这张图去网上搜相似图，返回模型答复 + 相似图标题列表

    走 Responses API 的 `image_search` 工具（只有 Responses 有）。实测：
      · 512 长边 + 关思考 ≈ 35 秒，能搜到标题里直接带角色名的图片；
      · 非角色图（静物）3 秒就结束、根本不触发工具、直接回答"图里没有角色"。
      · 计费是"每次工具调用"（北京区 48 元/1000 次），跟返回几张图无关，
        所以默认 max_results=0 = 不限条数，让模型自己决定（最多 100 张）。
    返回 {"called": bool, "answer": str, "results": [{"title","url"}], "error": str}
    """
    out: Dict[str, Any] = {"called": False, "answer": "", "results": [], "error": ""}
    if not image_bytes:
        out["error"] = "no_image"
        return out
    keep = max(0, int(max_results or 0))
    ask = "这张图里的角色/人物是谁？出自什么作品？"
    if keep:
        ask = (f"这张图里的角色/人物是谁？出自什么作品？"
               f"只需要最相似的前 {keep} 张结果，不用分析其他图片，直接给名字和作品名。")
    try:
        img_b64 = base64.b64encode(_shrink_image_bytes(image_bytes, max_side=max_side)).decode()
        client = _client(base_url, api_key, timeout=timeout)
        resp = client.responses.create(
            model=model_id,
            input=[{"role": "user", "content": [
                {"type": "input_text", "text": ask},
                {"type": "input_image", "image_url": f"data:image/jpeg;base64,{img_b64}"},
            ]}],
            tools=[{"type": "image_search"}],
            extra_body={"enable_thinking": False},
        )
        out["answer"] = (resp.output_text or "").strip()
        for item in (resp.output or []):
            if getattr(item, "type", "") == "image_search_call":
                out["called"] = True
                try:
                    hits = json.loads(getattr(item, "output", "") or "[]")
                except Exception:
                    hits = []
                for h in hits or []:
                    if isinstance(h, dict) and h.get("title"):
                        out["results"].append({"title": str(h.get("title"))[:120],
                                               "url": str(h.get("url") or "")})
                # 只留最相似的前 max_results 条（0 = 不限，全留着）
                if keep and len(out["results"]) > keep:
                    out["results"] = out["results"][:keep]
        LOG.info("认角色：图搜%s，相似图 %d 条，答复 %d 字",
                 "已触发" if out["called"] else "未触发", len(out["results"]), len(out["answer"]))
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        LOG.info("认角色：图搜失败（%s）", out["error"])
    return out


def _infer_name_from_search(answer: str, titles: List[str], base_url: str = "",
                            api_key: str = "") -> Dict[str, str]:
    """从图搜的答复 + 相似图标题里，抽一个可信的角色名

    相似图标题是"真实检索结果"，比模型凭记忆答的要可靠；但同名/配图馆也会乱，
    所以要求名字必须在答复或标题里真的出现过，否则一律返回空。
    """
    out: Dict[str, str] = {"name": "", "work": "", "confident": ""}
    evidence = "\n".join(f"- {t}" for t in titles[:10])
    text = (answer or "").strip()
    if not text and not evidence:
        return out
    sys_msg = (
        "你是信息抽取助手。下面是模型用「图搜图」搜到的结果标题，以及它对这张图的说明。"
        "请判断这张图里的角色叫什么、出自什么作品。只输出 JSON："
        '{"name": "角色名", "work": "作品名", "confident": true/false}\n'
        "规则：名字必须在下面的标题或说明里**原样出现过**，一个字都不能自己编；"
        "标题都是无关的配图/壁纸/表情包、看不出角色名 → confident=false、name 留空；"
        "角色名和作品名都写中文（有通用中文译名就用中文），不要写英文原名。"
    )
    user_msg = f"【相似图标题】\n{evidence or '（无）'}\n\n【模型说明】\n{text[:800] or '（无）'}"
    try:
        client = _client(base_url, api_key, timeout=25.0)
        resp = client.chat.completions.create(
            model=DEFAULT_SIMPLE_MODEL,
            messages=[{"role": "system", "content": sys_msg},
                      {"role": "user", "content": user_msg}],
            temperature=0,
            max_tokens=80,
            extra_body=_thinking_body(False),
        )
        raw = (resp.choices[0].message.content or "").strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(m.group(0)) if m else {}
        name = str(data.get("name") or "").strip()
        work = str(data.get("work") or "").strip()
        conf = data.get("confident")
        if name:
            pool_text = text + "\n" + evidence
            if name not in pool_text and work and work not in pool_text:
                LOG.info("认角色：图搜给出的名字 %s 在证据里没出现，不采信", name)
                return out
        out.update(name=name, work=work,
                   confident=str(bool(conf)).lower() if conf is not None else "")
    except Exception as exc:  # noqa: BLE001
        LOG.info("认角色：图搜结果抽取失败（%s）", str(exc)[:120])
    return out


def identify_character(image_url: str = "", image_path: str = "",
                       base_url: str = "", api_key: str = "",
                       model_id: str = DEFAULT_VISION_PRO_MODEL,
                       user_prompt: str = "", history_text: str = "",
                       enable_trace_moe: bool = True, verify_candidates: bool = True,
                       search_mode: str = "always",
                       vote: int = 1,
                       max_side: int = 768, thinking: bool = False,
                       enable_image_search: bool = False,
                       image_search_timeout: float = 90.0,
                       timeout: float = 90.0) -> Dict[str, Any]:
    """认角色：单次 pro 识别 + 可选联网搜近期 AI 娘 + trace.moe 出处 + AniList 候选校验

    search_mode: off=从不联网 / auto=先不搜、模型说拿不准才补一次 /
                 always=一开始就搜（默认：新角色/新番靠记忆必错，实测「沃爱你」那张
                 原神 7.0 的图不搜时给出阮·梅/伊涅芙/菈乌薇三个错误答案，一搜就对）
    vote: 投票次数（>1 时多温度并发，取多数；群聊默认 1 次，快比准重要）
    同步函数（main.py 用 _ai 包进线程池）。返回：
        {"text": 给群里的答复, "trace": trace.moe 结果或 None, "verified": [...]}
    """
    result: Dict[str, Any] = {"text": "", "trace": None, "verified": []}
    raw = _fetch_image_bytes(image_url=image_url, image_path=image_path)
    if not raw:
        result["text"] = "图我这边没拿到喵~ 再发一次试试"
        return result

    trace = trace_moe_lookup(raw) if enable_trace_moe else None
    result["trace"] = trace
    if trace:
        LOG.info("认角色：trace.moe 命中《%s》ep=%s sim=%.2f",
                 trace.get("title"), trace.get("episode"), trace.get("similarity") or 0)

    # 图搜图（千问 Responses 的 image_search）和下面的视觉识别同时跑：
    # 它慢（实测 35~50 秒），并行起来只要等最慢的那个，不额外叠加。
    _isearch_pool = None
    _isearch_fut = None
    if enable_image_search and base_url and api_key and not (trace and trace.get("title")):
        try:
            from concurrent.futures import ThreadPoolExecutor
            _isearch_pool = ThreadPoolExecutor(max_workers=1)
            _isearch_fut = _isearch_pool.submit(
                image_search_lookup, raw, base_url, api_key,
                DEFAULT_CHAT_MODEL, 512, image_search_timeout)
        except Exception as exc:  # noqa: BLE001
            LOG.info("认角色：图搜没能启动（%s）", str(exc)[:100])
            _isearch_pool = None

    prompt = (user_prompt or "这图里是谁？").strip()
    if trace and trace.get("title"):
        ep = trace.get("episode")
        at = trace.get("at")
        where = f"第{int(ep)}集" if isinstance(ep, (int, float)) and ep else ""
        clock = ""
        if isinstance(at, (int, float)):
            clock = f" {int(at)//60:02d}:{int(at)%60:02d} 附近"
        prompt += (f"\n（机器检索到的线索：这张图在动画《{trace['title']}》{where}{clock} 有很像的画面。"
                   "这只是自动检索的猜测、可能完全不对（同人图也常被误判），请以图为准，"
                   "明显不符就别采纳；角色名仍要你自己确认）")

    # 识别阶段绝对不喂聊天上下文（2026-11-25 用户反馈）：
    # 以前把 history_text 拼进 system，模型会被群友的猜测（"这是伊涅芙吧"）带跑，
    # 同一张图不同的聊天记录能给出不同答案。这里只看图，上下文交给上层另一个 LLM。
    sys_prompt = IDENTIFY_SYSTEM
    if history_text:
        LOG.info("认角色：忽略传入的聊天上下文 %d 字（识别阶段不掺上下文）", len(history_text))

    img_b64 = base64.b64encode(_shrink_image_bytes(raw, max_side=max_side)).decode()
    _messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
        ]},
    ]

    def _ask(temp: float, use_search: bool = False) -> str:
        """单次识别。use_search=True 走 Responses（只有那条路能挂 web_search 工具）

        联网很贵：实测同一张难图，带搜索 39 秒、不带 7~9 秒。所以默认是
        search_mode="auto"——先不搜，只有模型自己说"拿不准/像/候选"时才补一次搜索。
        """
        client = _client(base_url, api_key, timeout=timeout)
        if use_search:
            try:
                resp = client.chat.completions.create(
                    model=model_id,
                    messages=_messages,
                    temperature=temp,
                    max_tokens=1200,
                    extra_body={"enable_search": True, "enable_thinking": bool(thinking)},
                )
                text = (resp.choices[0].message.content or "").strip()
                if text:
                    return text
                LOG.info("认角色：联网那次没出正文，退回不联网重试")
            except Exception as e:
                LOG.info("认角色：联网搜索失败（%s），退回不联网", e)
        resp = client.chat.completions.create(
            model=model_id,
            messages=_messages,
            temperature=temp,
            max_tokens=900,
            extra_body=_thinking_body(thinking),
        )
        return (resp.choices[0].message.content or "").strip()

    # 单次识别（默认不再投票：同一模型多问几次不会认得更多，只是随机抖动；
    # 群里也不需要那么高的精确度，快比准重要）
    n_vote = max(1, int(vote or 1))
    temps = [0.45, 0.7, 0.95, 1.05][:n_vote] or [0.5]
    _mode = str(search_mode or "auto").lower()
    texts: List[str] = []
    try:
        if n_vote == 1:
            texts = [_ask(0.3, use_search=(_mode == "always"))]
            # auto：模型自己露出不确定，才补一次联网搜索（贵，实测 39 秒）
            if _mode == "auto" and texts and _looks_unsure(texts[0]):
                LOG.info("认角色：这次答案不确定，补一次联网搜索")
                try:
                    _searched = _ask(0.3, use_search=True)
                    if _searched and parse_identify_candidates(_searched):
                        texts = [_searched]
                    elif _searched:
                        texts = [_searched]
                except Exception as e:
                    LOG.info("认角色：补搜失败（%s），用原答案", e)
        else:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=n_vote) as pool:
                texts = [t for t in pool.map(lambda t: _ask(t), temps) if t]
    except Exception as e:
        LOG.error("认角色：模型调用失败（%s）", e)
        result["text"] = "喵喵看图看失败了喵~ 等下再问我试试"
        return result
    if not texts:
        result["text"] = "喵喵盯着看了半天，没看出这是谁喵~"
        return result

    def _norm(n: str) -> str:
        return re.sub(r"[\s《》〈〉「」『』（）()【】\[\]、,，。.:：·\-—_~～]", "", str(n or "")).lower()

    # 收图搜结果（视觉识别已经跑完，这里最多再等它剩下的时间）
    _isearch: Dict[str, Any] = {}
    if _isearch_fut is not None:
        try:
            _isearch = _isearch_fut.result(timeout=max(10.0, float(image_search_timeout))) or {}
        except Exception as exc:  # noqa: BLE001
            LOG.info("认角色：图搜超时/失败（%s），只用视觉结果", str(exc)[:120])
        finally:
            if _isearch_pool is not None:
                _isearch_pool.shutdown(wait=False)
    result["image_search"] = {
        "called": bool(_isearch.get("called")),
        "titles": [r.get("title", "") for r in (_isearch.get("results") or [])][:10],
        "name": "",
    }
    _search_name, _search_work, _search_conf = "", "", ""
    if _isearch.get("results") or _isearch.get("answer"):
        _smeta = _infer_name_from_search(
            str(_isearch.get("answer") or ""),
            [r.get("title", "") for r in (_isearch.get("results") or [])],
            base_url, api_key)
        if _smeta.get("confident") == "true" and _smeta.get("name"):
            _search_name = _smeta["name"]
            _search_work = _smeta.get("work", "")
            result["image_search"]["name"] = _search_name
            LOG.info("认角色：图搜认定 %s（%s），标题 %d 条",
                     _search_name, _search_work or "未注明作品",
                     len(_isearch.get("results") or []))

    per_sample = [parse_identify_candidates(t) for t in texts]
    heads = [_norm(c[0]["name"]) if c else "" for c in per_sample]
    # 票数：同名（含互相包含，如「旅行者空」与「空」）算一票
    best_name, best_votes = "", 0
    for i, h in enumerate(heads):
        if not h:
            continue
        cnt = sum(1 for j, other in enumerate(heads)
                  if other and (h == other or h in other or other in h))
        if cnt > best_votes:
            best_name, best_votes = h, cnt
    need = max(2, (len(texts) + 1) // 2)
    # 单次调用时没有"多数"可言：模型自己没说拿不准就采信它（群里要的是快，
    # 真要它更保守就把 image_identify_vote 设成 2/3）
    confident = bool(best_name) if len(texts) == 1 else (bool(best_name) and best_votes >= need)
    result["votes"] = {}
    for i, h in enumerate(heads):
        if h and best_name and (h == best_name or h in best_name or best_name in h):
            nm = per_sample[i][0]["name"] if per_sample[i] else h
            result["votes"][nm] = result["votes"].get(nm, 0) + 1
    LOG.info("认角色：%d 票 → 头部=%s(%d 票, 需 %d) %s",
             len(texts), best_name or "-", best_votes, need,
             "算确定" if confident else "拿不准")

    # 图搜采信：图搜是真的搜到了相似图、标题里直接写着名字，比模型凭记忆答的可靠。
    # 视觉拿不准 / 没认出来 / 两边不一致时，一律采信图搜。
    _adopt_search = False
    if _search_name:
        _sn = _norm(_search_name)
        _same = bool(best_name) and (best_name == _sn or best_name in _sn or _sn in best_name)
        if not best_name or not confident or not _same:
            if best_name and confident and not _same:
                LOG.info("认角色：视觉说 %s、图搜说 %s，采信图搜", best_name, _search_name)
            best_name = _sn
            confident = True
            _adopt_search = True
            result["image_search"]["adopted"] = True

    # 特征与候选：只作为内部草稿，随后统一改写成聊天口吻再发出去
    m_feat = re.search(r"①[^：:]*[：:]\s*(.+)", texts[0])
    feats = m_feat.group(1).strip()[:80] if m_feat else ""
    cand_pairs: List[str] = []
    for c in (per_sample[0][:2] if per_sample else []):
        s = f"{c['name']}（{c['work']}）" if c.get("work") else c["name"]
        if s not in cand_pairs:
            cand_pairs.append(s)
    cand_pairs = cand_pairs[:4]

    if confident:
        text = next((t for i, t in enumerate(texts) if heads[i] and best_name
                     and (heads[i] == best_name or heads[i] in best_name or best_name in heads[i])),
                    texts[0])
    else:
        # 票数不够：把特征和候选整理成"老实说拿不准"的草稿（随后还会再改写成聊天口吻）
        text = ""
        if cand_pairs:
            synth_sys = ("你是群里的猫娘喵喵，别人发了张图问是谁。下面给你机器识别出的特征和几个候选，"
                         "请整理成一到两句话的答复：允许说拿不准、说像谁；不许编造作品；"
                         "如果是同人/联名/换装要点明；结尾带“喵~”，不要分点、不要写理由。")
            synth_user = f"特征：{feats or '（无）'}\n候选：{' 或 '.join(cand_pairs)}"
            try:
                _lc = _client(base_url, api_key, timeout=min(30.0, timeout))
                _lr = _lc.chat.completions.create(
                    model=DEFAULT_CHAT_MODEL,
                    messages=[{"role": "system", "content": synth_sys},
                              {"role": "user", "content": synth_user}],
                    temperature=0.6, max_tokens=200,
                    extra_body=_thinking_body(False),
                )
                text = (_lr.choices[0].message.content or "").strip()
            except Exception as e:
                LOG.info("认角色：整理候选失败（%s），用兜底文案", e)
        if not text:
            guess = "、".join(cand_pairs[:2]) if cand_pairs else ""
            text = (f"这张我不太敢确定喵~ 看着{('像是' + guess) if guess else '有点眼熟但想不起来'}"
                    f"；{'特征：' + feats if feats else ''}")

    # 命中的角色名/作品（给日志和改写用）
    _name, _work = "", ""
    if _adopt_search:
        _name, _work = _search_name, _search_work
    elif confident and best_name and best_name in heads:
        _idx = heads.index(best_name)
        if _idx < len(per_sample) and per_sample[_idx]:
            _name = per_sample[_idx][0].get("name", "")
            _work = per_sample[_idx][0].get("work", "")

    # --- 只交付"事实"，不再在这一层写成聊天口吻（2026-11-25）---
    # 这一层不吃任何上下文，所以它也写不出贴合群聊的回复。结论（名字/作品/把握）
    # 交给上层带 history_text 的 darling_chat_text 去组织语言。
    result["raw"] = text
    result["name"] = _name
    result["work"] = _work
    result["confident"] = bool(confident)
    result["candidates"] = cand_pairs
    if confident and _name:
        result["fact"] = f"{_name}（{_work}）" if _work else _name
        result["text"] = result["fact"]
    elif cand_pairs:
        result["fact"] = ""
        result["guess"] = "、".join(cand_pairs[:2])
        result["text"] = f"不太敢确定喵~ 看着像是{result['guess']}"
    else:
        result["fact"] = ""
        result["guess"] = ""
        result["text"] = "没认出来是谁喵~"
    if not confident or not _name:
        # 兜底去掉分点符号和"②结论："这类标签，至少别像报告
        _clean = re.sub(r"[①②③④⑤⑥]\s*[^：:\n]{0,8}[：:]\s*", "", result["text"] or "")
        _clean = re.sub(r"(?m)^\s*候选[：:].*$", "", _clean).strip()
        result["text"] = _clean or result["text"]

    # 候选校验：只用于日志与候选排序（名字对不上作品就不认，避免「空」被配到别人的空）
    if verify_candidates:
        from concurrent.futures import ThreadPoolExecutor
        checks = []
        for c in per_sample[0][:2] if per_sample else []:
            checks.append(c)
        for c in (per_sample[heads.index(best_name)] if best_name and best_name in heads else [])[:1]:
            if c not in checks:
                checks.append(c)
        verified: List[Dict[str, Any]] = []
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                infos = list(pool.map(
                    lambda c: anilist_search_character(c["name"], hint_work=c.get("work") or ""),
                    checks[:3]))
            for cand, info in zip(checks, infos):
                if info:
                    verified.append({**cand, **info})
                    LOG.info("认角色：AniList 收录 %s → %s（%s）",
                             cand["name"], info.get("native") or info.get("full"),
                             "／".join(info.get("works") or []))
        except Exception:
            pass
        result["verified"] = verified

    # result["text"] 已在上面按"事实/候选/兜底"写好，这里不要再覆盖成 ①②③ 草稿
    return result


# ================================================================
# 图生图（改图）：doubao-seedream-5-5
#   用户引用一张图 + 一句「帮我改成…」→ 拿原图生成一张新图发回去。
#   watermark=False 就是关掉右下角的「AI生成」水印（官方参数，默认关闭）。
# ================================================================
DEFAULT_IMAGE_EDIT_MODEL = "doubao-seedream-5-5-261028"
# 方舟图片生成 endpoint（与 OpenAI 兼容，但 image / watermark 这些参数
# 用 requests 直接发更省事，SDK 的类型里没有它们）
IMAGE_GEN_PATH = "/images/generations"


def ai_judge_image_edit(prompt: str, base_url: str, api_key: str,
                        model_id: str = DEFAULT_SIMPLE_MODEL) -> str:
    """AI 意图识别：这条带图/引用图的消息，是「要改图」还是「只是看图/说事」

    关键词粗筛命中后才调这里，避免每条带图的消息都去生成（又贵又慢）。
    Returns:
        'edit' - 想让机器人对这张图动手（换风格 / 加删元素 / 调色 / 做成表情包…）
        'none' - 只是看图、问这是谁、拿图说事、闲聊天
    """
    try:
        client = _client(base_url, api_key, timeout=20.0)
        system = (
            "你是意图识别助手。用户发来/引用了一张图片，并对这张图说了一句话。"
            "判断他是不是想让机器人「修改这张图片的画面本身」（也就是图生图）。"
            "只输出JSON格式，不要输出任何其他内容。\n"
            "规则：\n"
            "- 要求改图：换成XX风格、画成XX、把A改成B、加上/去掉/删掉某样东西、调色、"
            "变清晰、修一下、做成表情包/头像/壁纸、抠图、放大、重绘、让图里的人穿XX… "
            "→ 输出 {\"action\": \"edit\"}\n"
            "- 一次连发了好几张图，要求合成/拼在一起/把A图里的东西放到B图里/换脸换背景 "
            "→ 也是改图，输出 {\"action\": \"edit\"}\n"
            "- 不是改图：问这是谁/什么角色/出自哪部、让我看看/评价/吐槽这张图、"
            "顺着图聊别的话题、跟这张图无关的话 → 输出 {\"action\": \"none\"}\n"
            "- 也不是改图：想改的是「图里的文字/代码/题目」而不是画面（改这段代码、"
            "解这道题、翻译/提取图里的文字），或者只是拿这张图当素材让你写文案、写诗 "
            "→ 输出 {\"action\": \"none\"}\n"
            "拿不准的时候一律输出 none。"
        )
        response = client.chat.completions.create(
            model=model_id,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            temperature=0,
            max_tokens=30,
            extra_body=_thinking_body(False),
        )
        text = (response.choices[0].message.content or "").strip()
        m = re.search(r'\{\s*"action"\s*:\s*"(edit|none)"\s*\}', text)
        action = m.group(1) if m else "none"
        LOG.info("改图意图识别: %s | 原文: %s", action, (prompt or "")[:50])
        return action
    except Exception as e:
        LOG.error("改图意图识别失败: %s", e)
        return "none"


def generate_image_edit(prompt: str, base_url: str = "", api_key: str = "",
                        image_url: str = "", image_path: str = "",
                        image_urls: Optional[List[str]] = None,
                        image_paths: Optional[List[str]] = None,
                        model_id: str = DEFAULT_IMAGE_EDIT_MODEL,
                        size: str = "1K", watermark: bool = False,
                        response_format: str = "url",
                        timeout: float = 180.0,
                        max_refs: int = 10) -> Dict[str, Any]:
    """图生图：原图 + 一句修改要求 → 生成一张新图（doubao-seedream-5-5）

    Args:
        prompt: 修改要求，例如「把这张图改成水彩画风格」
        image_url / image_path: 单张原图。本地路径优先；QQ 图床要带 Referer 才下得动，
            所以这里先取成字节，再用 base64 传给方舟（别指望方舟能直连 QQ 图床）。
        image_urls / image_paths: 多张参考图（同一个位置配对）。给多张时 image
            传数组 = 多图参考（Seedream-5.5 官方上限 10 张，usage.input_images 会等于张数），
            典型场景：「把这两张图合成一张」「把第二张图的背景换到第一张图上」。
        size: "1K" / "1.5K" / "2K" 或 "宽x高"。函数会自动按参考图比例换算成
            显式宽高并封顶 2,600,000 像素，确保落在官方 P<=2.61M 的最低价档
        watermark: False = 关掉右下角的「AI生成」水印
        response_format: "url"（默认，24 小时有效）或 "b64_json"
        max_refs: 最多送几张参考图（官方硬上限 10，超了直接报错）
    Returns:
        {"ok": bool, "url": str, "b64": str, "size": str, "refs": int, "error": str}
    """
    result: Dict[str, Any] = {"ok": False, "url": "", "b64": "", "size": "",
                              "refs": 0, "error": ""}
    base = (base_url or "").strip().rstrip("/") or "https://ark.cn-beijing.volces.com/api/v3"
    prompt = (prompt or "").strip()
    if not prompt:
        result["error"] = "提示词为空"
        return result
    if not (api_key or "").strip():
        result["error"] = "没有配置 API Key"
        return result

    # 参考图：urls / paths 两个列表按位配对（各自的空位可以留空串）；
    # 两个都没给就用单个 image_url / image_path，保持老调用方式不变
    _urls = [u or "" for u in (image_urls or [])]
    _paths = [p or "" for p in (image_paths or [])]
    pairs: List[tuple] = []
    for i in range(max(len(_urls), len(_paths))):
        pairs.append((_urls[i] if i < len(_urls) else "",
                      _paths[i] if i < len(_paths) else ""))
    if not pairs:
        pairs = [(image_url or "", image_path or "")]
    try:
        limit = max(1, min(10, int(max_refs)))
    except Exception:
        limit = 10
    pairs = pairs[:limit]

    # 每张都取成字节 → data URL（方舟拉不动 QQ 图床）
    images: List[str] = []
    reference_ratio: Optional[float] = None
    for _u, _p in pairs:
        data = _fetch_image_bytes(image_url=_u or "", image_path=_p or "")
        if not data:
            LOG.warning("图生图: 有一张参考图取不到（url=%s path=%s），跳过",
                        (_u or "")[:60], (_p or "")[:60])
            continue
        if reference_ratio is None:
            reference_ratio = _image_aspect_ratio(data)
        # 判断格式：png 保留透明通道（贴纸类改图需要），其它统一转 JPEG；
        # 太大的先压到长边 1536——既保住细节，又不至于把几 MB 塞进请求体
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif data[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        else:
            data = _shrink_image_bytes(data, max_side=1536, quality=90)
            mime = "image/jpeg"
        if len(data) > 900 * 1024:
            data = _shrink_image_bytes(data, max_side=1536, quality=88)
            mime = "image/jpeg"
        images.append("data:{};base64,{}".format(
            mime, base64.b64encode(data).decode("ascii")))
    if not images:
        result["error"] = "拿不到原图"
        return result

    payload = {
        "model": model_id,
        "prompt": prompt,
        # 单张传字符串，多张传数组（数组 = 多图参考）
        "image": images[0] if len(images) == 1 else images,
        # 显式宽高锁死最低价档，避免 2K 档位或模型自选尺寸超过 2.61M 像素
        "size": _fit_seedream_size(size or "1K", reference_ratio),
        "response_format": response_format or "url",
        "watermark": bool(watermark),
    }
    result["refs"] = len(images)
    try:
        resp = requests.post(
            f"{base}{IMAGE_GEN_PATH}",
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        if resp.status_code != 200:
            result["error"] = f"HTTP {resp.status_code}: {(resp.text or '')[:300]}"
            return result
        body = resp.json() or {}
        items = body.get("data") or []
        if not items:
            result["error"] = f"返回里没有图片: {str(body)[:300]}"
            return result
        item = items[0] or {}
        result["url"] = str(item.get("url") or "")
        result["b64"] = str(item.get("b64_json") or "")
        result["size"] = str(item.get("size") or "")
        result["ok"] = bool(result["url"] or result["b64"])
        if not result["ok"]:
            result["error"] = "返回里既没有 url 也没有 b64_json"
        else:
            LOG.info("图生图: %s → %s（%s，参考图 %d 张）", model_id,
                     result["size"] or "?",
                     "url" if result["url"] else "b64", result["refs"])
        return result
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        return result
