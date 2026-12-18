"""HandlersMixin：darling_chat 按职责拆分出的混入类。"""

import random
import re
import time
from datetime import datetime
from typing import List

from ncatbot.core import registrar
from ncatbot.event.qq import GroupMessageEvent, PrivateMessageEvent
from ncatbot.types import Image

from .ai_client import (
    VisualDarlingChat,
    ai_judge_reminder_intent,
    ai_judge_should_reply,
    chat_with_delete_tools,
    chat_with_tools,
    darling_chat_text,
    human_style_enabled,
    identify_character,
)
from .common import (
    _POKE_ACTIVE_SECS,
    _POKE_COOLDOWN_SECS,
    _POKE_STALE_SECS,
    DEFAULT_POKE_REPLIES,
    LOG,
    _ai,
    _is_sibling_command,
    _is_who_are_you,
    _who_are_you_reply,
    get_luoli_picture,
    random_galgame_pic,
)
from .text_utils import (
    clean_cq_codes,
    ensure_meow_tail,
    extract_after_think_tag,
    extract_at_user_ids,
    extract_links,
    has_reminder_intent,
)


class HandlersMixin:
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
                    LOG.info("混合触发: AI确认创建提醒意图，使用 Function Calling 模式")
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
                    LOG.info("混合触发: AI确认删除提醒意图，使用 Function Calling 模式")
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
                    LOG.info("混合触发: AI判断非闹钟意图，走正常聊天")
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
                LOG.info("混合触发(私聊): AI确认创建提醒意图，使用 Function Calling 模式")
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
                LOG.info("混合触发(私聊): AI确认删除提醒意图，使用 Function Calling 模式")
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
                LOG.info("混合触发(私聊): AI判断非闹钟意图，走正常聊天")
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
