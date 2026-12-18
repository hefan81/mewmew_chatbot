"""RVC 翻唱插件。

群里发 ``翻唱 晴天`` → 找歌 → 丢给本地 RVCSVC-API 后端做「人声分离 + 音色转换 + 混音」
→ 拿回成品 mp3 → 切片发语音 + 发完整文件。

设计取舍（都是踩过的坑）：

- **后端两种版本**：原版 8 参数只认「网易云 id / B站 BV」，Pro 版 19 参数才吃 mp3 直链。
  ``rvc_client.RvcClient`` 会先探 ``/gradio_api/info`` 再决定用哪种音源，
  所以同一个插件在两种后端上都能跑。
- **不做同步等待**：一首歌 30 秒～3 分钟，必须排队 + 异步，否则整个 bot 卡住。
- **没有 ffmpeg 也能用**：退化成发完整 mp3 文件。
- **每群/每人限额**：12GB 显存同时跑两首会 OOM，所以默认全局并发 1。
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from ncatbot.core import registrar
from ncatbot.event.qq import GroupMessageEvent, PrivateMessageEvent
from ncatbot.plugin import NcatBotPlugin
from ncatbot.utils import get_log

from nbot.config import apply_plugin_config, get_plugin_data_dir

from . import audio as audio_util
from .music_api import (
    bili_headers,
    bilibili_audio_url,
    clean_keyword,
    looks_like_url,
    resolve_source,
    search_bilibili,
    search_jkapi_all,
)
from .rvc_client import RvcClient

LOG = get_log("rvc_cover")

NYA = "喵~"

# 指令表：**长指令必须排在短指令前面**，否则「翻唱帮助」会被当成「翻唱 帮助」
_COMMANDS: Tuple[Tuple[str, str], ...] = (
    ("翻唱链接", "link"),
    ("linkcover", "link"),
    ("清唱链接", "linkcapella"),
    ("翻唱帮助", "help"),
    ("翻唱说明", "help"),
    ("coverhelp", "help"),
    ("翻唱状态", "status"),
    ("coverstatus", "status"),
    ("翻唱模型", "models"),
    ("covermodels", "models"),
    ("取消翻唱", "cancel"),
    ("cancelcover", "cancel"),
    ("清唱", "capella"),
    ("capella", "capella"),
    ("翻唱", "cover"),
    ("cover", "cover"),
)

# 指令后面必须跟一个分隔符（空格/标点）才算指令——
# 否则「翻唱了个啥」「翻唱起来」这种正常说话会被当成点歌（踩过：把「了个啥」当歌名搜了）。
_CMD_SEP = r"[\s\u3000\u00a0:：,，、.。!！?？~～/／|｜—–\-]"
# 书名号/引号/括号也当分隔符（「翻唱《晴天》」），但它们属于歌名，不吞掉
_CMD_OPENERS = "《「『“‘\"'（(【[{〔"
_CMD_ALTS = "|".join(
    re.escape(c) for c, _ in sorted(_COMMANDS, key=lambda kv: len(kv[0]), reverse=True)
)
_LINK_CMDS = "|".join(re.escape(c) for c in ("翻唱链接", "linkcover", "清唱链接"))
# 严格形式：指令 + 分隔符 + 歌名（或指令后直接结束，例如群里只发「翻唱」看帮助）
_CMD_RE = re.compile(
    r"^[／/]?\s*(?P<cmd>" + _CMD_ALTS + r")"
    r"(?=$|" + _CMD_SEP + r"|[" + re.escape(_CMD_OPENERS) + r"])"
    + _CMD_SEP + r"*(?P<rest>.*)$",
    re.S,
)
# 例外：链接指令允许和 URL 紧贴着写（「翻唱链接https://...」）
_LINK_CMD_RE = re.compile(
    r"^[／/]?\s*(?P<cmd>" + _LINK_CMDS + r")\s*(?P<rest>(?:https?://|www\.)\S.*)$",
    re.I | re.S,
)
_CMD_KIND = dict(_COMMANDS)

# 「翻唱 这首歌」这类说法等价于「翻唱 + 引用」
_QUOTED_WORDS = ("这首歌", "这歌", "这个", "这个文件", "这段", "这条", "它", "刚才那个", "上面那个")


def _match_command(text: str):
    """返回 (指令, 参数)；不是指令就返回 None。指令和参数之间必须有分隔符。"""
    t = (text or "").strip()
    if not t:
        return None
    for rx in (_CMD_RE, _LINK_CMD_RE):
        m = rx.match(t)
        if m:
            return m.group("cmd"), (m.group("rest") or "").strip()
    return None

_BAD_FILENAME = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _safe_name(text: str, limit: int = 60) -> str:
    """把歌名变成能当文件名用的字符串。"""
    s = _BAD_FILENAME.sub("_", (text or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" ._")
    return (s or "cover")[:limit]


def _quoted_label(name: str, seg_type: str) -> str:
    """引用文件/语音 → 给人看的歌名。

    ``云原神-喵喵翻唱.mp3`` 会先去掉扩展名，再去掉我们自己加的「-喵喵翻唱/清唱」后缀，
    免得成品变成 ``云原神-喵喵翻唱-喵喵翻唱.mp3``。
    """
    text = str(name or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    text = re.sub(r"\.(mp3|m4a|wav|flac|aac|ogg|amr|silk|slk|opus)$", "", text, flags=re.I)
    text = re.sub(r"[-_ ]?喵喵(翻唱|清唱)$", "", text).strip(" -_·")
    if not text:
        return "语音消息" if seg_type == "record" else "群文件音频"
    return text[:40]


def _song_label(display: str, limit: int = 30) -> str:
    """从「歌名 - 歌手」里只取歌名，给文件名用（用户要求：歌名+喵喵翻唱/清唱）。"""
    text = str(display or "").strip()
    for sep in (" - ", " – ", " — ", "－", "-"):
        if sep in text:
            head = text.split(sep, 1)[0].strip()
            if head:
                text = head
                break
    return _safe_name(text, limit)


class RvcCoverPlugin(NcatBotPlugin):
    name = "rvc_cover"
    version = "0.1.0"
    author = "NcatBot"
    description = "RVC 翻唱插件 — 群里发「翻唱 歌名」，自动找歌、人声分离、音色转换、发语音"

    # ------------------------------------------------------------ 生命周期
    async def on_load(self):
        self.init_defaults({
            # ---- 音源 ----
            "jkapi_api_key": "",
            "music_platform": "qq",      # 实测 qq 才稳定命中原唱，wy 大量返回翻唱/beat
            "enable_jkapi": True,
            "enable_bilibili": True,     # 老版后端只认 BV 号时的兜底
            # 先问谁：B 站是 DASH 音轨（AAC 192k 左右），比 jkapi 那些第三方直链稳，
            # 也基本不会遇到「加密 mp3」；但要多一步 view+playurl，大约多 1 秒。
            # 想换回 jkapi 优先就写 "jkapi,bilibili"。
            "music_source_order": "bilibili,jkapi",
            # ---- 后端 ----
            "rvc_base_url": "http://127.0.0.1:7860",
            "rvc_model": "",             # 空=自动用后端列表里的第一个
            "request_timeout": 600,
            # ---- 转换参数 ----
            "key_shift": 0,
            "adaptive_shift": True,
            "f0_method": "rmvpe",
            "vocal_vol": 0,
            "inst_vol": 0,
            "reverb": 4,
            "delay": 0,
            "uvr_choice": "",
            "split_duet": False,         # 12GB 显存建议关掉，男女声分轨很吃显存
            # ---- 队列与限额 ----
            "max_concurrent": 1,
            "queue_limit": 3,
            "per_user_cooldown": 120,    # 同一人两次点歌间隔（秒）
            "daily_limit": 20,           # 每人每天上限
            # ---- 发送 ----
            "send_voice": True,
            "preview_secs": 45,          # 语音条时长；QQ 单条一般 ≤60s
            "send_full_file": True,      # 再补一份完整 mp3
            "voice_segments": 1,         # 最多发几条语音（多了刷屏）
            "ffmpeg_path": "",
            # ---- 权限 ----
            "allowed_users": [],         # 空=所有人可用
            "allowed_groups": [],        # 空=所有群可用
        })
        apply_plugin_config(self)
        self.data.setdefault("daily", {})

        self._last_req: Dict[str, float] = {}
        self._queues: Dict[str, asyncio.Queue] = {}
        self._workers: Dict[str, asyncio.Task] = {}
        self._current: Dict[str, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(max(1, int(self.get_config("max_concurrent") or 1)))
        self._data_dir = str(get_plugin_data_dir("rvc_cover"))
        self._out_dir = os.path.join(self._data_dir, "output")
        os.makedirs(self._out_dir, exist_ok=True)

        ffmpeg = audio_util.find_ffmpeg(str(self.get_config("ffmpeg_path") or ""))
        base_url = str(self.get_config("rvc_base_url") or "")
        LOG.info(
            "翻唱插件已加载：后端=%s | ffmpeg=%s | 音源=jkapi(%s)+bilibili(%s) 顺序=%s",
            base_url or "(未配置)",
            ffmpeg or "未找到（将只发完整文件）",
            "on" if self.get_config("enable_jkapi") else "off",
            "on" if self.get_config("enable_bilibili") else "off",
            str(self.get_config("music_source_order") or "bilibili,jkapi"),
        )
        if not str(self.get_config("jkapi_api_key") or ""):
            LOG.warning("没有配置 jkapi_api_key，只能靠 B 站搜索或直链")

    async def on_close(self):
        for t in list(self._workers.values()):
            t.cancel()
        for t in list(self._current.values()):
            t.cancel()

    # ---------------------------------------------------------------- 工具
    def _client(self) -> RvcClient:
        return RvcClient(
            str(self.get_config("rvc_base_url") or ""),
            request_timeout=float(self.get_config("request_timeout") or 600),
        )

    def _ffmpeg(self) -> Optional[str]:
        return audio_util.find_ffmpeg(str(self.get_config("ffmpeg_path") or ""))

    async def _cached_source(self, client: RvcClient, display: str, url: str,
                             referer: str = "") -> str:
        """把直链音频抓到 ``data/cache/<歌名>.mp3``，返回本地路径（失败给 ""）。

        文件名故意用**歌名而不是时间戳**：后端把上传文件名当 UVR 分离缓存 key，
        名字稳定才能第二次直接命中缓存（实测同一首歌 80s → 9s）。

        抓完会**真解一小段**再算数：jkapi 的酷我源会给加密音频，看着是 mp3、
        ffprobe 也认，但解码时报 ``Header missing``，交给后端只会拿到一句
        看不懂的 ``ffmpeg returned error code: 1``。校验不过就当没拿到，
        交给上层去换下一个源。
        """
        slug = _safe_name(display or "source", 40)
        cache_dir = os.path.join(self._data_dir, "cache")
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except Exception:  # noqa: BLE001
            return ""
        path = os.path.join(cache_dir, f"{slug}.mp3")
        ff = self._ffmpeg()
        if os.path.isfile(path) and os.path.getsize(path) > 200 * 1024:
            good, why = audio_util.is_playable(path, ffmpeg=ff)
            if good:
                LOG.info("[翻唱] 音源命中本地缓存: %s", os.path.basename(path))
                return path
            LOG.warning("[翻唱] 本地缓存的音源放不出来（%s），删掉重下", why)
            try:
                os.remove(path)
            except Exception:  # noqa: BLE001
                pass
        ok = await client.download(
            url, path, timeout=180.0,
            headers=bili_headers(referer) if referer else None,
        )
        if ok and os.path.isfile(path) and os.path.getsize(path) > 200 * 1024:
            good, why = audio_util.is_playable(path, ffmpeg=ff)
            if good:
                return path
            LOG.warning("[翻唱] 音源校验不通过（%s）: %s", why, url[:90])
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:  # noqa: BLE001
            pass
        return ""

    async def _fetch_playable(
        self,
        client: RvcClient,
        query: str,
        display: str,
        url: str,
        is_link: bool = False,
        referer: str = "",
    ) -> Tuple[str, str]:
        """拿到一份**能解码**的本地音源，返回 ``(路径, 说明)``；都失败给 ``("", "")``。

        先试搜到的那首；放不出来（加密源）就再问 jkapi 要别的平台/别的结果的直链，
        一个个试——比直接跟用户说「翻唱失败」强得多。
        """
        local = await self._cached_source(client, display or query, url, referer=referer)
        if local:
            return local, ""

        if is_link:
            return "", ""

        tried = [url]
        try:
            alts = await search_jkapi_all(
                query,
                api_key=str(self.get_config("jkapi_api_key") or ""),
                plat=str(self.get_config("music_platform") or "qq"),
            )
        except Exception as exc:  # noqa: BLE001
            LOG.warning("[翻唱] 换源失败: %s", exc)
            alts = []

        async def _try(items: List[Dict[str, Any]], label: str) -> Tuple[str, str]:
            for alt in items:
                alt_url = str(alt.get("url") or "")
                if not alt_url or alt_url in tried:
                    continue
                tried.append(alt_url)
                alt_display = f"{alt.get('name')} - {alt.get('artist')}".strip(" -") or display
                LOG.info("[翻唱] %s重试: %s (%s)", label, alt_display, alt.get("platform"))
                local = await self._cached_source(client, alt_display, alt_url)
                if local:
                    return local, alt_display
            return "", ""

        local, alt_display = await _try(alts, "换源")
        if local:
            return local, alt_display

        # 还是不行：多半是「歌名带符号/太短」让 jkapi 只能给出加密的酷我源。
        # 这时拿搜到的歌手名再搜一次（歌名 + 歌手），经常能命中 QQ 源。
        retry_queries: List[str] = []
        for alt in alts[:3]:
            name = str(alt.get("name") or "").strip()
            for art in re.split(r"[、/,&]|feat\.?|ft\.?", str(alt.get("artist") or "")):
                art = art.strip()
                q = f"{name} {art}".strip()
                if name and art and len(q) > len(name) and q not in retry_queries:
                    retry_queries.append(q)
        for q in retry_queries[:2]:
            try:
                more = await search_jkapi_all(
                    q,
                    api_key=str(self.get_config("jkapi_api_key") or ""),
                    plat=str(self.get_config("music_platform") or "qq"),
                )
            except Exception:  # noqa: BLE001
                continue
            local, alt_display = await _try(more, f"按歌手「{q}」")
            if local:
                return local, alt_display
        return "", ""

    def _allowed(self, gid: str, uid: str) -> bool:
        groups = self.get_config("allowed_groups") or []
        users = self.get_config("allowed_users") or []
        if groups and str(gid) not in {str(g) for g in groups}:
            return False
        if users and str(uid) not in {str(u) for u in users}:
            return False
        return True

    def _quota_exceeded(self, uid: str) -> Tuple[bool, str]:
        cooldown = float(self.get_config("per_user_cooldown") or 0)
        if cooldown > 0:
            last = self._last_req.get(str(uid), 0.0)
            wait = cooldown - (time.time() - last)
            if wait > 0:
                return True, f"别急喵~ {int(wait) + 1} 秒后才能再点一首"
        limit = int(self.get_config("daily_limit") or 0)
        if limit > 0:
            today = time.strftime("%Y-%m-%d")
            daily = self.data.setdefault("daily", {})
            bucket = daily.setdefault(today, {})
            if int(bucket.get(str(uid), 0)) >= limit:
                return True, f"今天已经点了 {limit} 首啦，明天再来喵~"
        return False, ""

    def _bump_quota(self, uid: str) -> None:
        self._last_req[str(uid)] = time.time()
        today = time.strftime("%Y-%m-%d")
        daily = self.data.setdefault("daily", {})
        # 每天清一次旧记录，别让 data.json 无限膨胀
        for k in list(daily.keys()):
            if k != today:
                daily.pop(k, None)
        bucket = daily.setdefault(today, {})
        bucket[str(uid)] = int(bucket.get(str(uid), 0)) + 1
        try:
            self._save_data()
        except Exception as e:  # noqa: BLE001
            LOG.warning("保存点歌计数失败: %s", e)

    # ------------------------------------------------------------ 消息入口
    @registrar.qq.on_group_message()
    async def on_group_message(self, event: GroupMessageEvent):
        await self._dispatch(event, is_group=True)

    @registrar.qq.on_private_message()
    async def on_private_message(self, event: PrivateMessageEvent):
        await self._dispatch(event, is_group=False)

    @staticmethod
    def _plain_text(event) -> str:
        text = getattr(event.message, "text", None) or ""
        if text.strip():
            return text.strip()
        raw = (getattr(event, "raw_message", "") or "").strip()
        raw = re.sub(r"\[CQ:at,qq=\d+\]\s*", "", raw)
        raw = re.sub(r"\[CQ:reply,[^\]]*\]\s*", "", raw)
        raw = re.sub(r"\[CQ:[^\]]*\]", "", raw)
        return raw.strip()

    @staticmethod
    def _seg_field(seg, key: str) -> str:
        """从消息段里取一个字段（兼容 dict / 段对象 / pydantic 数据）。"""
        data = None
        if isinstance(seg, dict):
            data = seg.get("data")
        else:
            data = getattr(seg, "data", None)
            if data is None:
                data = getattr(seg, "_data", None)
        value = None
        if isinstance(data, dict):
            value = data.get(key)
        elif data is not None:
            value = getattr(data, key, None)
            if value is None:
                try:
                    value = data.get(key)
                except Exception:  # noqa: BLE001
                    value = None
        if value in (None, ""):
            value = getattr(seg, key, None)
        return str(value) if value not in (None, "") else ""

    @classmethod
    def _seg_type(cls, seg) -> str:
        if isinstance(seg, dict):
            return str(seg.get("type") or "").lower()
        t = getattr(seg, "_type", None) or getattr(seg, "type", None)
        if not t:
            t = cls._seg_field(seg, "type")
        return str(t or "").lower()

    async def _quoted_audio(self, event, gid: str):
        """把「被引用的那条消息」里的音频找出来：{"url","label","kind"} 或 None。

        群里常见的两种：
        * 群文件（mp3）：段是 ``file``，带 url / file_id / name；
        * 语音消息：段是 ``record``，带 url（.amr，ffmpeg 能解）。
        """
        try:
            from ncatbot.types import Reply

            replies = event.message.filter(Reply)
            if not replies:
                return None
            reply_id = getattr(replies[0], "id", "") or ""
            if not reply_id:
                return None
            msg = await self.api.qq.query.get_msg(message_id=reply_id)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("[翻唱] 取引用消息失败: %s", exc)
            return None
        if not msg:
            return None
        segs = msg.get("message", []) if isinstance(msg, dict) else getattr(msg, "message", [])
        for seg in segs or []:
            seg_type = self._seg_type(seg)
            if seg_type not in ("file", "record"):
                continue
            url = self._seg_field(seg, "url")
            name = self._seg_field(seg, "name") or self._seg_field(seg, "file")
            if not url:
                file_id = self._seg_field(seg, "file_id") or self._seg_field(seg, "id")
                if file_id and gid:
                    try:
                        url = str(await self.api.qq.query.get_group_file_url(gid, file_id) or "")
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("[翻唱] 取群文件链接失败: %s", exc)
                        url = ""
            if not url:
                continue
            label = _quoted_label(name, seg_type)
            LOG.info("[翻唱] 引用音源: %s（%s）", label, seg_type)
            return {"url": url, "label": label, "kind": seg_type}
        return None

    async def _dispatch(self, event, is_group: bool):
        text = self._plain_text(event)
        if not text:
            return
        matched = _match_command(text)
        if not matched:
            return
        cmd, arg = matched
        kind = _CMD_KIND.get(cmd, "")
        gid = str(event.group_id) if is_group else ""
        uid = str(event.user_id)

        if not self._allowed(gid, uid):
            await self._reply(event, is_group, "这个群/你还没被允许点歌喵~")
            return

        if kind == "help":
            await self._reply(event, is_group, self._help_text())
            return
        if kind == "status":
            await self._reply(event, is_group, await self._status_text())
            return
        if kind == "models":
            await self._reply(event, is_group, await self._models_text())
            return
        if kind == "cancel":
            await self._cancel(gid or uid, event, is_group)
            return

        if kind in ("cover", "capella", "link", "linkcapella"):
            if kind in ("cover", "capella"):
                # 引用了一条 mp3/语音、又没写歌名 → 就用被引用的那个音频
                quoted = await self._quoted_audio(event, gid)
                if quoted and (not arg or clean_keyword(arg) in _QUOTED_WORDS):
                    await self._submit(event, is_group, kind, quoted["label"], quoted=quoted)
                    return
                if not arg and not quoted:
                    await self._reply(
                        event, is_group,
                        "要翻唱哪首呀喵~ 例：翻唱 晴天\n"
                        "（也可以**引用**群里的一条 mp3/语音，再说「翻唱」）")
                    return
            if not arg:
                await self._reply(event, is_group, "要翻唱哪首呀喵~ 例：翻唱 晴天")
                return
            await self._submit(event, is_group, kind, arg)

    async def _reply(self, event, is_group: bool, text: str):
        try:
            if is_group:
                await self.api.qq.messaging.send_group_msg(str(event.group_id), [
                    {"type": "text", "data": {"text": text}}
                ])
            else:
                await self.api.qq.messaging.send_private_msg(str(event.user_id), [
                    {"type": "text", "data": {"text": text}}
                ])
        except Exception as e:  # noqa: BLE001
            LOG.error("发送文字失败: %s", e)

    # ------------------------------------------------------------ 帮助/状态
    def _help_text(self) -> str:
        return (
            "🎤 翻唱用法喵~\n"
            "· 翻唱 歌名 —— 自动找歌并翻唱（例：翻唱 晴天）\n"
            "· 清唱 歌名 —— 只要人声，不要伴奏\n"
            "· 翻唱链接 <音频直链> —— 用自己的音源\n"
            "· 引用群里的 mp3/语音 + 「翻唱」 —— 直接翻那条（例：引用文件，发「翻唱」）\n"
            "· 翻唱状态 —— 看后端和排队情况\n"
            "· 翻唱模型 —— 看后端里有哪几个音色\n"
            "· 取消翻唱 —— 取消当前这一首\n"
            "「歌名 歌手」写全一点更容易搜到原唱喵~\n"
            "⚠️ 指令和歌名之间要打空格（「翻唱晴天」这种会被当成普通聊天）"
        )

    async def _status_text(self) -> str:
        client = self._client()
        ok, detail = await client.health()
        roles = await client.load_signature() if ok else []
        version = "Pro（支持直链）" if ok and client.supports_direct_link else ("原版（只认BV/网易云id）" if ok else "-")
        models: List[str] = []
        if ok:
            try:
                models = await client.list_models()
            except Exception:
                models = []
        model_now = str(self.get_config("rvc_model") or "") or (models[0] if models else "未探测到")
        ffmpeg = self._ffmpeg()
        lines = [
            f"后端：{'✅ 在线' if ok else '❌ 离线'}（{self.get_config('rvc_base_url')} {detail}）",
            f"后端版本：{version} | 参数个数：{len(roles) or '未知'}",
            f"当前音色：{model_now} | 可用 {len(models)} 个",
            f"ffmpeg：{ffmpeg or '未安装（只发完整文件）'}",
            f"排队中：{sum(q.qsize() for q in self._queues.values())} 首 | 正在录：{len(self._current)} 首",
        ]
        return "\n".join(lines)

    async def _models_text(self) -> str:
        client = self._client()
        ok, detail = await client.health()
        if not ok:
            return f"后端连不上喵~（{detail}）"
        models = await client.list_models()
        if not models:
            return "后端没报出模型列表喵~（可能还在加载，点一下 WebUI 的「🔄 刷新」）"
        now = str(self.get_config("rvc_model") or "")
        body = "\n".join(f"· {m}{'  ← 当前' if now and m == now else ''}" for m in models[:30])
        return f"可用音色（{len(models)} 个）：\n{body}"

    # ------------------------------------------------------------ 队列/取消
    def _queue_key(self, gid: str, uid: str) -> str:
        return f"g:{gid}" if gid else f"p:{uid}"

    async def _submit(self, event, is_group: bool, kind: str, arg: str,
                      quoted: Optional[Dict[str, str]] = None):
        gid = str(event.group_id) if is_group else ""
        uid = str(event.user_id)
        key = self._queue_key(gid, uid)

        blocked, why = self._quota_exceeded(uid)
        if blocked:
            await self._reply(event, is_group, why)
            return

        q = self._queues.get(key)
        if q is None:
            q = asyncio.Queue()
            self._queues[key] = q
        limit = int(self.get_config("queue_limit") or 3)
        if q.qsize() >= limit:
            await self._reply(event, is_group, f"这边还排着 {q.qsize()} 首呢喵~ 等会儿再来吧")
            return

        a_capella = kind in ("capella", "linkcapella")
        is_link = kind in ("link", "linkcapella")
        if is_link and not looks_like_url(arg):
            await self._reply(event, is_group, "链接好像不太对喵~ 要 http 开头的音频地址")
            return

        payload = {
            "event": event,
            "is_group": is_group,
            "gid": gid,
            "uid": uid,
            "nickname": str(getattr(getattr(event, "sender", None), "card", "") or
                            getattr(getattr(event, "sender", None), "nickname", "") or uid),
            "query": arg,
            "a_capella": a_capella,
            "is_link": is_link,
            "quoted": quoted or None,
        }
        await q.put(payload)
        self._bump_quota(uid)

        action = "清唱" if a_capella else "翻唱"
        if quoted:
            what = f"你引用的「{quoted.get('label') or '这段音频'}」"
        elif is_link:
            what = "你给的链接"
        else:
            what = f"「{clean_keyword(arg)}」"
        await self._reply(
            event, is_group,
            f"🎤 收到！正在{action}{what}{NYA} 请耐心等待喵～",
        )

        worker = self._workers.get(key)
        if worker is None or worker.done():
            self._workers[key] = asyncio.create_task(self._worker_loop(key))

    async def _worker_loop(self, key: str):
        q = self._queues.get(key)
        if q is None:
            return
        while True:
            try:
                item = q.get_nowait()
            except asyncio.QueueEmpty:
                break
            task = asyncio.create_task(self._run_one(item))
            self._current[key] = task
            try:
                await task
            except asyncio.CancelledError:
                LOG.info("[翻唱] 会话 %s 的任务被取消", key)
            except Exception as e:  # noqa: BLE001
                LOG.error("[翻唱] 任务异常: %s", e)
                try:
                    await self._reply(item["event"], item["is_group"], f"翻车了喵~ {e}")
                except Exception:
                    pass
            finally:
                self._current.pop(key, None)
                q.task_done()
        self._workers.pop(key, None)

    async def _cancel(self, key_part: str, event, is_group: bool):
        key = f"g:{key_part}" if is_group else f"p:{key_part}"
        task = self._current.get(key)
        q = self._queues.get(key)
        dropped = 0
        if q is not None:
            while True:
                try:
                    q.get_nowait()
                    q.task_done()
                    dropped += 1
                except asyncio.QueueEmpty:
                    break
        if task and not task.done():
            task.cancel()
            await self._reply(event, is_group, f"好，这首不录了喵~（另外清掉排队 {dropped} 首）")
            return
        if dropped:
            await self._reply(event, is_group, f"清掉了排队的 {dropped} 首喵~")
            return
        await self._reply(event, is_group, "现在没有在录的歌喵~")

    # -------------------------------------------------------------- 主流程
    async def _run_one(self, item: Dict[str, Any]):
        event = item["event"]
        is_group = item["is_group"]
        gid, uid = item["gid"], item["uid"]
        query = item["query"]
        a_capella = item["a_capella"]

        async with self._sem:
            started = time.time()
            client = self._client()
            ok, detail = await client.health()
            if not ok:
                await self._reply(event, is_group,
                                  f"翻唱后端没起来喵~（{self.get_config('rvc_base_url')}：{detail}）\n"
                                  f"双击桌面上的「AI翻唱后端」图标，等它把两个黑窗口都开起来就行")
                return

            await client.load_signature()
            supports_direct = client.supports_direct_link

            # ---- 1. 找音源 ----
            source = ""
            display = ""
            referer = ""
            quoted = item.get("quoted") or {}
            if quoted.get("url"):
                # 用户引用了群里的 mp3 / 语音：直接用那条消息里的音频
                source = str(quoted["url"])
                display = str(quoted.get("label") or "引用音频")
                LOG.info("[翻唱] 使用引用音源: %s", display)
                if not supports_direct:
                    LOG.info("[翻唱] 后端是原版，靠上传本地文件绕过直链限制")
            elif item["is_link"]:
                source = query.strip()
                display = source[:60]
            else:
                # 音源顺序由配置决定，默认先 B 站（DASH 音轨质量比 jkapi 那些第三方直链稳）
                order = [s.strip().lower()
                         for s in str(self.get_config("music_source_order") or "").split(",")
                         if s.strip()]
                if not order:
                    order = ["bilibili", "jkapi"]
                res = await resolve_source(
                    query,
                    api_key=str(self.get_config("jkapi_api_key") or ""),
                    plat=str(self.get_config("music_platform") or "qq"),
                    enable_jkapi=bool(self.get_config("enable_jkapi")),
                    enable_bilibili=bool(self.get_config("enable_bilibili")),
                    order=order,
                )
                if not res.get("ok"):
                    await self._reply(event, is_group, res.get("error") or "没搜到这首歌喵~")
                    return
                display = res.get("display") or clean_keyword(query)
                referer = str(res.get("referer") or "")
                if not supports_direct and res["kind"] in ("jkapi", "direct", "bilibili"):
                    # 老版后端只认「网易云 id / B站 BV」，直链会走到 split('id=') 报错
                    bi = None
                    if res["kind"] == "bilibili" and res.get("bv"):
                        bi = {"bv": res["bv"], "title": res.get("title") or display}
                    else:
                        bi = await search_bilibili(query)
                    if not bi:
                        await self._reply(
                            event, is_group,
                            "后端是原版（只认网易云 id 或 B站 BV 号）喵~ 没搜到对应的 B 站视频，"
                            "换首歌名试试，或者升级成 Pro 整合包",
                        )
                        return
                    source = bi["bv"]
                    display = f"{bi['title'][:40]}（B站 {source}）"
                    referer = ""
                    LOG.info("[翻唱] 老版后端，改用 BV 号: %s", source)
                else:
                    source = res.get("url") or res.get("bv") or ""
                if not source:
                    await self._reply(event, is_group, "没拿到可用的音源喵~")
                    return

            # 兜底情况：手里只有 B 站 BV 号（例如用户直接发了 `翻唱链接 BV...`），
            # 而 Pro 后端只吃 http(s) 直链（喂 BV 会报「直链必须以 http:// 或 https:// 开头！」），
            # 这里再换一次；老版后端本来就认 BV，保持原样。
            if source and not source.lower().startswith(("http://", "https://")):
                if supports_direct:
                    audio = await bilibili_audio_url(source)
                    if not audio:
                        await self._reply(
                            event, is_group,
                            f"「{_song_label(display or query)}」只在 B 站找到视频，"
                            "但我没取到它的音频喵~（可能是番剧、要大会员，或者视频被锁了）\n"
                            "换个歌名再试试，或者用「翻唱链接 <mp3 直链>」直接给喵喵一个音频",
                        )
                        return
                    source = str(audio.get("url") or "")
                    referer = str(audio.get("referer") or "")
                    if not source:
                        await self._reply(event, is_group, "B 站这条视频没给出音频地址喵~")
                        return
                    LOG.info("[翻唱] B 站视频换成音频直链: %s", source[:90])

            # ---- 2. 选模型 ----
            model = str(self.get_config("rvc_model") or "")
            if not model:
                try:
                    models = await client.list_models()
                except Exception:
                    models = []
                model = models[0] if models else ""
            if not model:
                LOG.warning("[翻唱] 后端没报出模型，按空模型提交（后端会用默认）")

            # ---- 2.5 自己先把音频抓到本地，再上传给后端 ----
            # 这么绕有两个实际好处（都是实测出来的）：
            # 1) 后端按「上传文件名」当 UVR 缓存 key，同一个歌名第二次直接命中缓存
            #    （实测 5 分钟整首歌 80s → 重复点同一首只剩 9s）；
            # 2) 直链有防盗链/会过期，本地落盘一份可以复用，重试也不用重新搜歌。
            upload_path = ""
            local_src = ""
            if source.startswith(("http://", "https://")):
                if quoted.get("url"):
                    # 引用来的音频是「用户点名的这一条」，换源没有意义，直接下+校验
                    local_src = await self._cached_source(client, display or "引用音频", source)
                    if not local_src:
                        await self._reply(
                            event, is_group,
                            f"你引用的「{display}」我放不出来喵~（可能不是音频，或者链接已经过期了）\n"
                            "可以先把文件重新发一次再引用，或者用「翻唱链接 <音频直链>」",
                        )
                        return
                else:
                    local_src, alt_display = await self._fetch_playable(
                        client, query, display or query, source,
                        is_link=bool(item["is_link"]), referer=referer)
                    if not local_src:
                        await self._reply(
                            event, is_group,
                            f"「{_song_label(display or query)}」这几个平台的音源都放不出来喵~"
                            "（搜到的是加密音频，后端解不了）\n"
                            "换个歌名再试试，或者用「翻唱链接 <音频直链>」直接给它一个 mp3",
                        )
                        return
                    if alt_display:
                        display = alt_display
            if local_src:
                upload_path = await client.upload(local_src) or ""
                if not upload_path:
                    LOG.warning("[翻唱] 上传音频失败，回退成让后端自己下直链")
            if quoted.get("url") and not upload_path and not supports_direct:
                await self._reply(
                    event, is_group,
                    "后端是原版（只认网易云 id 或 B站 BV 号），没法直接吃你引用的这个文件喵~\n"
                    "上传也没成功，等会儿再试一次或者升级成 Pro 整合包")
                return
            use_source = "" if upload_path else source

            # ---- 3. 调后端 ----
            LOG.info("[翻唱] 开始：会话=%s 音源=%s 模型=%s 清唱=%s 本地上传=%s",
                     gid or uid, display, model, a_capella, bool(upload_path))
            res = await client.convert(
                source=use_source,
                model=model,
                key_shift=int(self.get_config("key_shift") or 0),
                vocal_vol=float(self.get_config("vocal_vol") or 0),
                inst_vol=float(self.get_config("inst_vol") or 0),
                reverb=float(self.get_config("reverb") or 4),
                delay=float(self.get_config("delay") or 0),
                uvr=str(self.get_config("uvr_choice") or ""),
                f0_method=str(self.get_config("f0_method") or "rmvpe"),
                adaptive_shift=bool(self.get_config("adaptive_shift")),
                a_capella=a_capella,
                split_duet=bool(self.get_config("split_duet")),
                upload_file=upload_path or None,
                on_progress=lambda p: LOG.debug("[翻唱] 进度: %s", p),
            )
            if not res.get("ok"):
                await self._reply(event, is_group, f"翻唱失败了喵~ {res.get('error')}")
                return

            file_url = res.get("file_url") or res.get("remote_url") or ""
            if not file_url:
                await self._reply(event, is_group, "后端说好了但没给文件地址喵~")
                return

            # ---- 4. 抓回本地 ----
            stamp = time.strftime("%Y%m%d_%H%M%S")
            slug = _safe_name(display or query, 40)
            local = os.path.join(self._out_dir, f"{stamp}_{slug}.mp3")
            if not await client.download(file_url, local):
                await self._reply(event, is_group, "成品下载失败了喵~ 看看后端日志")
                return
            size_mb = os.path.getsize(local) / (1024 * 1024)
            cost = time.time() - started

            # ---- 5. 发送 ----
            await self._send_result(event, is_group, local, display, size_mb, cost, a_capella)
            LOG.info("[翻唱] 完成：%s %.1fMB 耗时%.1fs", display, size_mb, cost)
            self._cleanup_old_files()

    async def _send_result(self, event, is_group: bool, local: str,
                          display: str, size_mb: float, cost: float, a_capella: bool):
        gid = str(event.group_id) if is_group else ""
        uid = str(event.user_id)
        ffmpeg = self._ffmpeg()
        dur = audio_util.probe_duration(local, ffmpeg=ffmpeg) if ffmpeg else None
        kind = "清唱" if a_capella else "翻唱"
        title = f"{kind}：{display}"
        # 文件名按用户要求：歌名 + (喵喵翻唱 / 喵喵清唱)
        song = _song_label(display)
        file_name = f"{song}-喵喵{kind}.mp3"
        sent_voice = 0

        if bool(self.get_config("send_voice")) and ffmpeg:
            try:
                preview_secs = float(self.get_config("preview_secs") or 45)
                # 从高潮处切，而不是从 0:00 开始（前奏当语音条听感很差）
                pieces = audio_util.chorus_preview(
                    local, self._out_dir, ffmpeg,
                    segment_secs=min(preview_secs, 60.0),
                    limit=max(1, int(self.get_config("voice_segments") or 1)),
                )
                for p in pieces:
                    try:
                        if is_group:
                            await self.api.qq.send_group_record(gid, os.path.abspath(p))
                        else:
                            await self.api.qq.send_private_record(uid, os.path.abspath(p))
                        sent_voice += 1
                    except Exception as e:  # noqa: BLE001
                        LOG.warning("[翻唱] 发语音失败（改发文件）: %s", e)
                        break
                    await asyncio.sleep(0.8)
            except Exception as e:  # noqa: BLE001
                LOG.warning("[翻唱] 切语音片段失败: %s", e)

        if bool(self.get_config("send_full_file")):
            name = file_name
            try:
                # 用「上传群文件」动作而不是 file 消息段，大文件更稳
                if is_group:
                    await self.api.qq.file.upload_group_file(gid, os.path.abspath(local), name)
                else:
                    await self.api.qq.file.upload_private_file(uid, os.path.abspath(local), name)
            except Exception as e:  # noqa: BLE001
                LOG.warning("[翻唱] 发文件失败: %s", e)
                if not sent_voice:
                    await self._reply(event, is_group, f"成品出来了但发不出去喵~ {e}")
                    return

        tail = f"（{audio_util.fmt_duration(dur)} · {size_mb:.1f}MB · 用时 {cost:.0f}s）"
        if not sent_voice and not bool(self.get_config("send_full_file")):
            await self._reply(event, is_group, f"{title} 好了{tail} 但没有可用的发送方式喵~")
        elif not ffmpeg:
            await self._reply(event, is_group,
                              f"{title} 好了{tail}\n（没装 ffmpeg，所以只能发整个文件喵~）")

    def _cleanup_old_files(self, keep_secs: float = 86400.0) -> None:
        """清掉一天前的成品，别把磁盘堆满。"""
        now = time.time()
        try:
            for fn in os.listdir(self._out_dir):
                p = os.path.join(self._out_dir, fn)
                if os.path.isfile(p) and now - os.path.getmtime(p) > keep_secs:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        except Exception:
            pass
