"""每日活跃用户与消息量统计。

默认读取 SnowLuma 的 ``messages.db``。工具只做只读查询，输出中不包含消息
正文、昵称或 QQ 号，只包含按日期聚合的数量。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from . import config as cfg
from . import usage
from .config import ConfigError

__all__ = [
    "DailyStats",
    "Message",
    "StatsError",
    "aggregate",
    "iter_snowluma_messages",
    "main",
    "render_table",
    "render_usage_table",
]


class StatsError(RuntimeError):
    """统计数据库不存在、无法读取或配置缺失。"""


@dataclass(frozen=True)
class Message:
    """统计所需的最小消息字段。"""

    timestamp: float
    user_id: str
    is_bot: bool
    is_group: bool


@dataclass(frozen=True)
class DailyStats:
    """一天的聚合结果。"""

    day: date
    active_users: int
    messages: int
    bot_messages: int
    group_messages: int
    private_messages: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.day.isoformat(),
            "active_users": self.active_users,
            "messages": self.messages,
            "bot_messages": self.bot_messages,
            "group_messages": self.group_messages,
            "private_messages": self.private_messages,
        }


def _normalize_row(
    event_name: Any,
    is_group: Any,
    timestamp: Any,
    raw_data: Any,
) -> Message | None:
    """把 SnowLuma 的一行转换成 Message；非消息事件返回 None。"""

    name = str(event_name or "")
    if not (name.startswith("group_message") or name.startswith("private_message")):
        return None

    try:
        data = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("post_type") not in (None, "message", "message_sent"):
        return None

    user_id = data.get("user_id")
    sender = data.get("sender")
    if user_id is None and isinstance(sender, dict):
        user_id = sender.get("user_id")
    if user_id is None:
        return None

    message_type = data.get("message_type")
    if message_type == "group":
        group_event = True
    elif message_type == "private":
        group_event = False
    else:
        group_event = bool(is_group) if is_group is not None else name.startswith("group_message")

    event_time: Any = timestamp
    if not isinstance(event_time, (int, float)) or event_time <= 0:
        event_time = data.get("time")
    if not isinstance(event_time, (int, float)) or event_time <= 0:
        return None

    self_id = data.get("self_id")
    is_bot = data.get("post_type") == "message_sent" or (
        self_id is not None and str(user_id) == str(self_id)
    )
    return Message(
        timestamp=float(event_time),
        user_id=str(user_id),
        is_bot=is_bot,
        is_group=group_event,
    )


def iter_snowluma_messages(db_path: str | Path) -> Iterator[Message]:
    """流式读取 SnowLuma ``messages`` 表。数据库只以只读方式打开。"""

    target = Path(db_path).expanduser().resolve()
    if not target.is_file():
        raise StatsError(f"找不到 SnowLuma 消息数据库：{target}")

    try:
        connection = sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise StatsError(f"无法打开消息数据库 {target}：{exc}") from exc

    try:
        cursor = connection.execute(
            "SELECT event_name, is_group, timestamp, data FROM messages"
        )
        for event_name, is_group, timestamp, raw_data in cursor:
            message = _normalize_row(event_name, is_group, timestamp, raw_data)
            if message is not None:
                yield message
    except sqlite3.Error as exc:
        raise StatsError(f"读取消息数据库 {target} 失败：{exc}") from exc
    finally:
        connection.close()


def aggregate(
    messages: Iterable[Message],
    tz: tzinfo | None = None,
) -> tuple[list[DailyStats], dict[str, Any]]:
    """按本地日期聚合。``active_users`` 和 ``messages`` 只统计非机器人消息。"""

    local_tz = tz or datetime.now().astimezone().tzinfo
    buckets: dict[date, dict[str, Any]] = {}
    all_users: set[str] = set()

    for message in messages:
        day = datetime.fromtimestamp(message.timestamp, local_tz).date()
        bucket = buckets.setdefault(
            day,
            {
                "users": set(),
                "messages": 0,
                "bot_messages": 0,
                "group_messages": 0,
                "private_messages": 0,
            },
        )
        if message.is_bot:
            bucket["bot_messages"] += 1
            continue
        bucket["messages"] += 1
        if message.is_group:
            bucket["group_messages"] += 1
        else:
            bucket["private_messages"] += 1
        bucket["users"].add(message.user_id)
        all_users.add(message.user_id)

    rows = [
        DailyStats(
            day=day,
            active_users=len(bucket["users"]),
            messages=bucket["messages"],
            bot_messages=bucket["bot_messages"],
            group_messages=bucket["group_messages"],
            private_messages=bucket["private_messages"],
        )
        for day, bucket in sorted(buckets.items())
    ]
    totals = {
        "days": len(rows),
        "active_users": len(all_users),
        "messages": sum(row.messages for row in rows),
        "bot_messages": sum(row.bot_messages for row in rows),
        "group_messages": sum(row.group_messages for row in rows),
        "private_messages": sum(row.private_messages for row in rows),
    }
    return rows, totals


def render_table(rows: Sequence[DailyStats], totals: Mapping[str, Any]) -> str:
    """渲染简单的制表符分隔表格。"""

    lines = ["日期\t活跃用户\t用户消息\t群消息\t私聊消息\tBot消息"]
    for row in rows:
        lines.append(
            f"{row.day.isoformat()}\t{row.active_users}\t{row.messages}\t"
            f"{row.group_messages}\t{row.private_messages}\t{row.bot_messages}"
        )
    lines.append(
        f"合计（{totals.get('days', len(rows))} 天）\t{totals.get('active_users', 0)}\t"
        f"{totals.get('messages', 0)}\t{totals.get('group_messages', 0)}\t"
        f"{totals.get('private_messages', 0)}\t{totals.get('bot_messages', 0)}"
    )
    return "\n".join(lines)


def render_usage_table(rows: Sequence[usage.DailyUsage], totals: Mapping[str, Any]) -> str:
    """渲染 AI 调用用量表。缓存命中率按 缓存输入 token / 全部输入 token 计算。"""

    lines = [
        "日期\tAPI调用\t失败调用\t输入Token\t输出Token\t总Token\t缓存命中率\t联网搜索\t图片搜索\t平均耗时ms"
    ]
    for row in rows:
        lines.append(
            f"{row.day.isoformat()}\t{row.api_calls}\t{row.failed_api_calls}\t"
            f"{row.prompt_tokens}\t{row.completion_tokens}\t{row.total_tokens}\t"
            f"{row.cache_hit_rate * 100:.1f}%\t{row.web_search_calls}\t"
            f"{row.image_search_calls}\t{row.avg_duration_ms:.0f}"
        )
    lines.append(
        f"合计（{totals.get('days', len(rows))} 天）\t{totals.get('api_calls', 0)}\t"
        f"{totals.get('failed_api_calls', 0)}\t{totals.get('prompt_tokens', 0)}\t"
        f"{totals.get('completion_tokens', 0)}\t{totals.get('total_tokens', 0)}\t"
        f"{float(totals.get('cache_hit_rate', 0.0)) * 100:.1f}%\t"
        f"{totals.get('web_search_calls', 0)}\t{totals.get('image_search_calls', 0)}\t"
        f"{float(totals.get('avg_duration_ms', 0.0)):.0f}"
    )
    return "\n".join(lines)


def _database_from_config(config_file: Path) -> Path | None:
    config = cfg.load_config(config_file)
    raw = cfg.get_path_setting("snowluma_db", config)
    if not raw:
        return None
    return cfg.resolve_path(raw, base=config_file.parent)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m nbot.stats",
        description=(
            "按天统计 SnowLuma 消息数据库中的活跃用户数和消息数，以及本地 AI "
            "调用用量（token、缓存命中率、联网搜索次数）。"
        ),
    )
    parser.add_argument("--database", type=Path, help="SnowLuma messages.db 路径；覆盖配置文件中的路径")
    parser.add_argument(
        "--metrics",
        type=Path,
        help="本地 AI 用量日志路径；默认 <data_dir>/metrics/usage.jsonl",
    )
    parser.add_argument("--config", type=Path, help="配置文件路径；默认使用 nbot.config 的配置入口")
    parser.add_argument("--days", type=int, help="只显示最近 N 天（含今天）；缺省显示全部有记录的日期")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而不是表格")
    args = parser.parse_args(argv)
    if args.days is not None and args.days <= 0:
        parser.error("--days 必须是正整数")

    try:
        if args.database is not None:
            db_path = args.database.expanduser().resolve()
        else:
            config_file = args.config.expanduser().resolve() if args.config else cfg.config_path()
            db_path = _database_from_config(config_file)
            if db_path is None:
                raise StatsError(
                    f"未配置 SnowLuma 消息数据库。请在 {config_file} 的 "
                    "nbot.paths.snowluma_db 中填写路径，或使用 --database 指定。"
                )

        local_tz = datetime.now().astimezone().tzinfo
        config_file = args.config.expanduser().resolve() if args.config else cfg.config_path()
        if args.metrics is not None:
            metrics_file = args.metrics.expanduser().resolve()
        else:
            metrics_file = usage.metrics_path(
                cfg.load_config(config_file),
                base=config_file.parent,
            )
        messages: Iterable[Message] = iter_snowluma_messages(db_path)
        usage_events: Iterable[dict[str, Any]] = usage.iter_usage_events(metrics_file)
        start: date | None = None
        if args.days is not None:
            today = datetime.now(local_tz).date()
            start = today - timedelta(days=args.days - 1)
            messages = (
                message
                for message in messages
                if start <= datetime.fromtimestamp(message.timestamp, local_tz).date() <= today
            )
            usage_events = (
                event
                for event in usage_events
                if isinstance(event.get("ts"), (int, float))
                and start
                <= datetime.fromtimestamp(float(event["ts"]), local_tz).date()
                <= today
            )

        rows, totals = aggregate(messages, local_tz)
        usage_rows, usage_totals = usage.aggregate_usage(usage_events, local_tz)
        if start is not None and args.days is not None:
            existing = {row.day: row for row in rows}
            rows = [
                existing.get(
                    start + timedelta(days=offset),
                    DailyStats(start + timedelta(days=offset), 0, 0, 0, 0, 0),
                )
                for offset in range(args.days)
            ]
            totals["days"] = len(rows)
            existing_usage = {row.day: row for row in usage_rows}
            usage_rows = [
                existing_usage.get(
                    start + timedelta(days=offset),
                    usage.DailyUsage(start + timedelta(days=offset)),
                )
                for offset in range(args.days)
            ]
            usage_totals["days"] = len(usage_rows)

        if args.json:
            print(
                json.dumps(
                    {
                        "rows": [row.to_dict() for row in rows],
                        "totals": totals,
                        "usage_rows": [row.to_dict() for row in usage_rows],
                        "usage_totals": usage_totals,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if not rows:
                print("没有找到消息记录。")
            else:
                print(render_table(rows, totals))
            if usage_rows:
                print()
                print(render_usage_table(usage_rows, usage_totals))
            elif start is None:
                print("AI 用量：暂无记录。")
        return 0
    except (StatsError, ConfigError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
