"""BufferingMixin：darling_chat 按职责拆分出的混入类。"""

import asyncio
import time
import traceback

from .ai_client import (
    ai_judge_should_reply,
    darling_chat_text,
    human_style_enabled,
)
from .common import (
    LOG,
    _ai,
    _GroupRef,
)
from .text_utils import (
    ensure_meow_tail,
    extract_after_think_tag,
)


class BufferingMixin:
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
