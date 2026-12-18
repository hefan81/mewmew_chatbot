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

实现按职责拆分为多个模块：
  common / text_utils / reminders / ai_client / code_runner，
  以及 state / messaging / meme / buffering / unlimited / speech / context / handlers 混入类；
  本模块是插件入口，`DarlingChatPlugin` 由这些混入类与 NcatBotPlugin 组合而成。
"""

import asyncio
import os
from collections import OrderedDict
from typing import Any, Dict

# NcatBot 5.5.7 中 plugin 与 core 互相导入；先加载 core 可避免直接导入
# 本插件（如测试收集）时触发 ncatbot 的循环导入。
import ncatbot.core  # noqa: F401
from ncatbot.plugin import NcatBotPlugin

from nbot.config import (
    apply_plugin_config,
    get_developer_name,
    get_developer_qq,
    get_plugin_data_dir,
)

from .ai_client import (
    deep_thinking_enabled,
    human_style_enabled,
    set_deep_thinking,
    set_human_style,
    set_owner_info,
    set_web_search_tool,
    web_search_tool_enabled,
)
from .buffering import BufferingMixin
from .code_runner import CodeRunner
from .common import (
    _IMAGE_EXTS,
    _POKE_ACTIVE_SECS,
    _POKE_COOLDOWN_SECS,
    _POKE_STALE_SECS,
    _SIBLING_COMMANDS,
    _SIBLING_RE,
    _SIBLING_SEP,
    _WHO_ARE_YOU_WORDS,
    _WHO_TAIL_PUNCT,
    DEFAULT_POKE_REPLIES,
    LOG,
    _ai,
    _build_image_index,
    _GroupRef,
    _image_index,
    _is_sibling_command,
    _is_who_are_you,
    _qq_image_roots,
    _resolve_local_image,
    _who_are_you_reply,
    get_luoli_picture,
    random_galgame_pic,
)
from .context import ContextMixin
from .handlers import HandlersMixin
from .meme import MemeMixin
from .messaging import MessagingMixin
from .reminders import ReminderManager
from .speech import SpeechMixin
from .state import StateMixin
from .text_utils import (
    _HARD_TASK_KEEP_WORDS,
    _MEOW_TAIL_PUNCT,
    clean_cq_codes,
    ends_with_meow_wave,
    ensure_meow_tail,
    extract_after_think_tag,
    extract_at_user_ids,
    extract_links,
    has_reminder_intent,
    split_into_sentences,
    strip_bot_prefix,
    strip_echo_prefix,
)
from .unlimited import UnlimitedMixin

__all__ = [
    "LOG",
    "DEFAULT_POKE_REPLIES",
    "_POKE_COOLDOWN_SECS",
    "_POKE_STALE_SECS",
    "_POKE_ACTIVE_SECS",
    "_SIBLING_COMMANDS",
    "_SIBLING_SEP",
    "_SIBLING_RE",
    "_GroupRef",
    "_is_sibling_command",
    "_WHO_ARE_YOU_WORDS",
    "_WHO_TAIL_PUNCT",
    "_is_who_are_you",
    "_who_are_you_reply",
    "_IMAGE_EXTS",
    "_image_index",
    "_qq_image_roots",
    "_build_image_index",
    "_resolve_local_image",
    "_ai",
    "get_luoli_picture",
    "random_galgame_pic",
    "ReminderManager",
    "CodeRunner",
    "DarlingChatPlugin",
    "strip_bot_prefix",
    "strip_echo_prefix",
    "extract_after_think_tag",
    "clean_cq_codes",
    "extract_links",
    "_HARD_TASK_KEEP_WORDS",
    "_MEOW_TAIL_PUNCT",
    "split_into_sentences",
    "ends_with_meow_wave",
    "ensure_meow_tail",
    "has_reminder_intent",
    "extract_at_user_ids",
]


class DarlingChatPlugin(
    StateMixin,
    MessagingMixin,
    MemeMixin,
    BufferingMixin,
    UnlimitedMixin,
    SpeechMixin,
    ContextMixin,
    HandlersMixin,
    NcatBotPlugin,
):
    name = "darling_chat"
    version = "1.6.42"
    author = "hefan81"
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
            "owner_name": "",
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
        # 身份、API Key、地址和路径由仓库根的 nbot.config 统一管理。
        apply_plugin_config(self)
        set_deep_thinking(
            bool(self.get_config("deep_thinking")),
            smart=bool(self.get_config("deep_thinking_smart")),
        )
        set_human_style(bool(self.get_config("human_style")))
        set_owner_info(str(self.get_config("owner_name") or get_developer_name()),
                       str(self.get_config("good_id") or get_developer_qq()))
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
        reminder_dir = str(get_plugin_data_dir("darling_chat"))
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
