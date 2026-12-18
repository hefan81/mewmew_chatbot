"""ReminderManager 特征测试。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

import pytest

from plugins.darling_chat.main import ReminderManager


async def _cancel_tasks(manager: ReminderManager) -> None:
    tasks = [t for t in manager._tasks if not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


class _Messaging:
    def __init__(self):
        self.group_calls = []
        self.private_calls = []

    async def send_group_msg(self, group_id, message):
        self.group_calls.append((group_id, message))

    async def send_private_msg(self, user_id, message):
        self.private_calls.append((user_id, message))


class _FakeAPI:
    def __init__(self):
        self.qq = type("QQ", (), {"messaging": _Messaging()})()


@pytest.fixture
async def manager(tmp_path):
    m = ReminderManager(str(tmp_path))
    yield m
    await _cancel_tasks(m)


async def test_create_list_delete_and_persist(manager, tmp_path):
    future = time.time() + 3600
    r = manager.create_reminder(future, "喝水", "111", group_id="222")
    assert r["id"]
    assert manager.list_reminders_for_user("111", group_id="222") == [r]
    assert manager.list_reminders_for_user("111", group_id="333") == []
    assert manager.list_reminders_for_group("222") == [r]
    assert "喝水" in manager.format_reminders([r])

    reloaded = ReminderManager(str(tmp_path))
    assert [x["id"] for x in reloaded.reminders] == [r["id"]]
    await _cancel_tasks(reloaded)

    deleted = manager.delete_reminder_by_id(r["id"])
    assert deleted is not None
    assert manager.delete_reminder_by_id("missing") is None
    assert manager.list_reminders_for_group("222") == []


async def test_private_reminders_isolated(manager):
    future = time.time() + 3600
    private = manager.create_reminder(future, "私聊", "111", is_private=True)
    group = manager.create_reminder(future, "群聊", "111", group_id="222")
    assert manager.list_reminders_for_user("111", is_private=True) == [private]
    assert manager.list_reminders_for_user("111", group_id="222") == [group]
    assert manager.list_reminders_for_group("222") == [group]
    assert manager.list_reminders_for_group("333") == []


async def test_format_empty(manager):
    assert manager.format_reminders([]) == "（该用户当前没有任何已设置的提醒）"


async def test_run_group_reminder(manager, monkeypatch):
    api = _FakeAPI()
    manager.set_api(api)
    monkeypatch.setattr("plugins.darling_chat.reminders.random.uniform", lambda a, b: 0.0)
    fired = []
    manager.on_trigger_callback = lambda uid, gid: fired.append((uid, gid))

    reminder = {
        "id": "rid",
        "trigger_time": time.time() - 1,
        "content": "喝水",
        "user_id": "111",
        "group_id": "222",
        "repeat_rule": "none",
        "repeat_weekday": -1,
        "is_private": False,
        "created_at": time.time(),
    }
    manager.reminders.append(reminder)
    await manager._run_reminder(reminder)

    assert api.qq.messaging.group_calls
    group_id, message = api.qq.messaging.group_calls[0]
    assert group_id == "222"
    assert message[0]["type"] == "at" and message[0]["data"]["qq"] == "111"
    assert "喝水" in message[1]["data"]["text"]
    assert fired == [("111", "222")]
    assert reminder not in manager.reminders


async def test_run_private_reminder(manager):
    api = _FakeAPI()
    manager.set_api(api)
    fired = []
    manager.on_trigger_callback = lambda uid, gid: fired.append((uid, gid))

    reminder = {
        "id": "priv",
        "trigger_time": time.time() - 1,
        "content": "休息",
        "user_id": "111",
        "group_id": "",
        "repeat_rule": "none",
        "repeat_weekday": -1,
        "is_private": True,
        "created_at": time.time(),
    }
    manager.reminders.append(reminder)
    await manager._run_reminder(reminder)

    assert api.qq.messaging.private_calls
    user_id, message = api.qq.messaging.private_calls[0]
    assert user_id == "111"
    assert "休息" in message[0]["data"]["text"]
    assert fired == [("111", None)]


async def test_daily_reschedule(manager):
    now = datetime.now()
    reminder = {
        "id": "daily",
        "trigger_time": (now - timedelta(minutes=1)).timestamp(),
        "content": "日报",
        "user_id": "111",
        "group_id": "222",
        "repeat_rule": "daily",
        "repeat_weekday": -1,
        "is_private": False,
        "created_at": now.timestamp(),
    }
    manager.reminders.append(reminder)
    manager._reschedule_recurring(reminder)
    new_trigger = datetime.fromtimestamp(reminder["trigger_time"])
    assert new_trigger > now
    old_trigger = now - timedelta(minutes=1)
    assert abs((new_trigger - old_trigger).total_seconds() - 86400) < 5
    assert "daily" in manager._task_map
