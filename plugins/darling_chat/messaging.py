"""MessagingMixin：darling_chat 按职责拆分出的混入类。"""

import asyncio
import base64
import os
import random
import re
import tempfile
import time
from typing import Any, Dict, List, Optional

import requests

from .ai_client import (
    DEFAULT_ARK_BASE_URL,
    DEFAULT_IMAGE_EDIT_MODEL,
    DEFAULT_SIMPLE_MODEL,
    VisualDarlingChat,
    ai_judge_image_edit,
    darling_chat_text,
    generate_image_edit,
)
from .common import (
    LOG,
    _ai,
    _resolve_local_image,
)
from .text_utils import (
    ensure_meow_tail,
    extract_after_think_tag,
    split_into_sentences,
    strip_bot_prefix,
)


class MessagingMixin:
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
        for attempt in range(retries):
            try:
                message = [{"type": "image", "data": {"file": image_url}}]
                await self.api.qq.messaging.send_group_msg(event.group_id, message)
                return True
            except Exception as e:
                LOG.error("发送图片失败(第%d次): %s", attempt + 1, e)
                if attempt < retries - 1:
                    await asyncio.sleep(2.0 * (attempt + 1))  # 递增等待：2s、4s
        try:
            await event.reply(text="发送图片失败了喵~ ")
        except Exception:
            pass
        return False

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
