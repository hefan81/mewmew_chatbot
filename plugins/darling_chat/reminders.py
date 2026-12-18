"""darling_chat 定时提醒管理器（asyncio 调度 + JSON 持久化）。"""

import asyncio
import json
import os
import random
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from .common import LOG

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
