"""SpeechMixin：darling_chat 按职责拆分出的混入类。"""

import asyncio
import time
from typing import Tuple

from .common import (
    LOG,
)


class SpeechMixin:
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
