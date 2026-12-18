"""每日统计工具测试。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from nbot import stats, usage

TZ = timezone(timedelta(hours=8))


def _timestamp(day: int, hour: int = 12) -> int:
    return int(datetime(2026, 12, day, hour, tzinfo=TZ).timestamp())


def _message(
    event_name: str,
    is_group: int,
    timestamp: int,
    user_id: str,
    *,
    self_id: str = "999",
    raw: str | None = None,
) -> tuple[str, int, int, str]:
    if raw is not None:
        return event_name, is_group, timestamp, raw
    data = {
        "post_type": "message",
        "message_type": "group" if is_group else "private",
        "user_id": user_id,
        "self_id": self_id,
        "time": timestamp,
    }
    return event_name, is_group, timestamp, json.dumps(data)


def _create_db(tmp_path: Path, rows: list[tuple[str, int, int, str]]) -> Path:
    target = tmp_path / "messages.db"
    connection = sqlite3.connect(target)
    connection.execute(
        "CREATE TABLE messages (event_name TEXT, is_group INTEGER, timestamp INTEGER, data TEXT)"
    )
    connection.executemany("INSERT INTO messages VALUES (?, ?, ?, ?)", rows)
    connection.commit()
    connection.close()
    return target


def test_iter_and_aggregate_snowluma_messages(tmp_path: Path) -> None:
    day1 = _timestamp(17)
    day2 = _timestamp(18)
    rows = [
        _message("group_message", 1, day1, "101"),
        _message("group_message", 1, day1, "102"),
        _message("group_message", 1, day1, "999"),  # 机器人自己
        ("group_recall", 1, day1, "{}"),  # 非消息事件
        _message("group_message", 1, day1, "x", raw="not json"),
        _message("private_message_nt", 0, day2, "101"),
        _message("private_message_nt", 0, day2, "101"),
        _message("private_message_nt", 0, day2, "103"),
    ]
    db = _create_db(tmp_path, rows)

    daily, totals = stats.aggregate(stats.iter_snowluma_messages(db), TZ)

    assert [row.to_dict() for row in daily] == [
        {
            "date": "2026-12-17",
            "active_users": 2,
            "messages": 2,
            "bot_messages": 1,
            "group_messages": 2,
            "private_messages": 0,
        },
        {
            "date": "2026-12-18",
            "active_users": 2,
            "messages": 3,
            "bot_messages": 0,
            "group_messages": 0,
            "private_messages": 3,
        },
    ]
    assert totals == {
        "days": 2,
        "active_users": 3,
        "messages": 5,
        "bot_messages": 1,
        "group_messages": 2,
        "private_messages": 3,
    }


def test_cli_json_and_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = _create_db(tmp_path, [_message("group_message", 1, _timestamp(17), "101")])

    assert stats.main(["--database", str(db), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["totals"]["active_users"] == 1
    assert payload["rows"][0]["date"] == "2026-12-17"

    assert stats.main(["--database", str(db)]) == 0
    output = capsys.readouterr().out
    assert "日期\t活跃用户" in output
    assert "2026-12-17" in output


def test_cli_reads_relative_database_from_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create_db(tmp_path, [_message("group_message", 1, _timestamp(17), "101")])
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "nbot:\n  paths:\n    snowluma_db: messages.db\n",
        encoding="utf-8",
    )

    assert stats.main(["--config", str(config_file), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["totals"]["messages"] == 1


def test_cli_fills_missing_days(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    today = datetime.now().astimezone().date()
    local_tz = datetime.now().astimezone().tzinfo
    noon = datetime(today.year, today.month, today.day, 12, tzinfo=local_tz)
    db = _create_db(tmp_path, [_message("group_message", 1, int(noon.timestamp()), "101")])

    assert stats.main(["--database", str(db), "--days", "2", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["date"] for row in payload["rows"]] == [
        (today - timedelta(days=1)).isoformat(),
        today.isoformat(),
    ]
    assert payload["rows"][0]["messages"] == 0


def test_cli_errors_for_missing_database(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert stats.main(["--database", str(tmp_path / "missing.db")]) == 1
    error = capsys.readouterr().err
    assert "找不到 SnowLuma 消息数据库" in error


def test_cli_json_includes_ai_usage(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = _create_db(tmp_path, [_message("group_message", 1, _timestamp(17), "101")])
    metrics = tmp_path / "metrics" / "usage.jsonl"
    response = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            prompt_tokens_details=SimpleNamespace(cached_tokens=80),
        )
    )
    assert usage.record_api_call(
        model="qwen3.8-flash",
        api="chat.completions",
        response=response,
        timestamp=_timestamp(17),
        path=metrics,
    )

    assert stats.main(
        ["--database", str(db), "--metrics", str(metrics), "--json"]
    ) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["usage_totals"]["api_calls"] == 1
    assert payload["usage_totals"]["cache_hit_rate"] == 0.8
    assert payload["usage_rows"][0]["total_tokens"] == 120

    assert stats.main(["--database", str(db), "--metrics", str(metrics)]) == 0
    output = capsys.readouterr().out
    assert "缓存命中率" in output
    assert "2026-12-17" in output
