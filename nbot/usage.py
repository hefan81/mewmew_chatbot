"""本地 AI 用量记录、联网搜索计数和每日汇总。

插件通过 ``ai_client`` 发起的每次模型调用都会由 :func:`wrap_openai_client`
自动记录一行 JSON 到 ``<data_dir>/metrics/usage.jsonl``。记录只包含调用元数据
（API 类型、模型、耗时、token 数量、缓存 token、搜索计数和成功/失败），
不包含 prompt、回复正文、用户标识或密钥。

统计文件只用于本机排查和 ``python -m nbot.stats`` 报表，目录默认被
``.gitignore`` 排除。写记录失败不会影响正常 API 调用。
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any

from . import config as cfg

__all__ = [
    "DailyUsage",
    "aggregate_usage",
    "extract_search_counts",
    "extract_usage",
    "iter_usage_events",
    "metrics_path",
    "record_api_call",
    "wrap_openai_client",
]

METRICS_SUBDIR = "metrics"
USAGE_FILENAME = "usage.jsonl"
_WRITE_LOCK = threading.Lock()

_USAGE_ZERO = {
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "total_tokens": 0,
    "cached_tokens": 0,
    "reasoning_tokens": 0,
}
_SEARCH_ZERO = {
    "web_search_calls": 0,
    "image_search_calls": 0,
}


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _to_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _to_float(value: Any) -> float:
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def metrics_path(
    config: Mapping[str, Any] | None = None,
    base: str | Path | None = None,
) -> Path:
    """返回 AI 用量记录文件路径。

    ``base`` 为相对 ``data_dir`` 的解析基准，通常传配置文件所在目录。不传时
    使用 ``nbot.config`` 的默认解析规则。
    """

    full = config if config is not None else cfg.load_config()
    raw = cfg.get_path_setting("data_dir", full) or "data"
    if base is not None:
        data_dir = cfg.resolve_path(raw, base=base)
    else:
        data_dir = cfg.get_data_dir(full)
    return data_dir / METRICS_SUBDIR / USAGE_FILENAME


def extract_usage(response: Any) -> dict[str, int]:
    """从 OpenAI 兼容响应（Chat Completions 或 Responses）提取 token 计数。"""

    usage = _field(response, "usage")
    if usage is None:
        return dict(_USAGE_ZERO)

    prompt = _to_int(_field(usage, "prompt_tokens"))
    if not prompt:
        prompt = _to_int(_field(usage, "input_tokens"))
    completion = _to_int(_field(usage, "completion_tokens"))
    if not completion:
        completion = _to_int(_field(usage, "output_tokens"))
    total = _to_int(_field(usage, "total_tokens"))
    if not total:
        total = prompt + completion

    details = _field(usage, "prompt_tokens_details") or _field(
        usage, "input_tokens_details"
    )
    cached = _to_int(_field(details, "cached_tokens")) if details is not None else 0
    if not cached:
        cached = _to_int(_field(usage, "prompt_cache_hit_tokens"))
    if not cached:
        cached = _to_int(_field(usage, "cache_read_input_tokens"))

    completion_details = _field(
        usage, "completion_tokens_details"
    ) or _field(usage, "output_tokens_details")
    reasoning = (
        _to_int(_field(completion_details, "reasoning_tokens"))
        if completion_details is not None
        else 0
    )
    if not reasoning:
        reasoning = _to_int(_field(usage, "reasoning_tokens"))

    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": cached,
        "reasoning_tokens": reasoning,
    }


def _tool_count(tools: Any, name: str) -> int:
    entry = _field(tools, name)
    if entry is None:
        return 0
    count = _to_int(_field(entry, "num_requests"))
    if not count:
        count = _to_int(_field(entry, "count"))
    if not count and not isinstance(entry, Mapping):
        count = _to_int(entry)
    return count


def extract_search_counts(response: Any) -> dict[str, int]:
    """提取 Responses 输出和 usage 中可观测的联网/图片搜索次数。

    Responses API 的 ``tool_usage`` 是官方计数；缺失时退回到统计
    ``output`` 中 ``web_search_call``/``image_search_call`` 条目。Chat
    Completions 的搜索计数来自 ``usage.x_tools``（调用方需带
    ``include_tool_usage=true``，由本模块的客户端包装器自动补上）。
    """

    web_calls = 0
    image_calls = 0
    output = _field(response, "output")
    if isinstance(output, (list, tuple)):
        for item in output:
            item_type = str(_field(item, "type", "") or "")
            if item_type == "web_search_call":
                web_calls += 1
            elif item_type == "image_search_call":
                image_calls += 1

    tool_usage = _field(response, "tool_usage")
    if tool_usage is not None:
        web_calls = max(web_calls, _tool_count(tool_usage, "web_search"))
        image_calls = max(image_calls, _tool_count(tool_usage, "image_search"))

    usage = _field(response, "usage")
    x_tools = _field(usage, "x_tools")
    if x_tools is not None:
        web_calls = max(
            web_calls,
            _tool_count(x_tools, "search"),
            _tool_count(x_tools, "web_search"),
        )
        image_calls = max(
            image_calls,
            _tool_count(x_tools, "image_search"),
            _tool_count(x_tools, "image"),
        )

    plugins = _field(usage, "plugins")
    if plugins is not None:
        web_calls = max(web_calls, _tool_count(plugins, "search"))

    return {
        "web_search_calls": web_calls,
        "image_search_calls": image_calls,
    }


def record_api_call(
    *,
    model: str,
    api: str,
    response: Any = None,
    ok: bool = True,
    duration_ms: float = 0.0,
    search_requested: bool = False,
    image_search_requested: bool = False,
    timestamp: float | None = None,
    path: str | Path | None = None,
) -> bool:
    """追加一条 API 调用记录；成功写入返回 True。

    这个函数是统计链路，不参与业务判断。任何序列化或文件错误都会被吞掉，
    避免统计目录不可写时拖垮聊天。
    """

    try:
        usage = extract_usage(response) if ok and response is not None else dict(_USAGE_ZERO)
        searches = (
            extract_search_counts(response)
            if ok and response is not None
            else dict(_SEARCH_ZERO)
        )
        event: dict[str, Any] = {
            "ts": float(timestamp if timestamp is not None else time.time()),
            "api": str(api or ""),
            "model": str(model or ""),
            "ok": bool(ok),
            "duration_ms": round(max(0.0, float(duration_ms or 0.0)), 2),
            "web_search_requested": bool(search_requested),
            "image_search_requested": bool(image_search_requested),
            **usage,
            **searches,
        }
        target = Path(path).expanduser() if path is not None else metrics_path()
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with _WRITE_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
        return True
    except Exception:  # noqa: BLE001 - 统计失败不能影响正常调用
        return False


@dataclass(frozen=True)
class DailyUsage:
    """一天的 AI 调用与 token 用量汇总。"""

    day: date
    api_calls: int = 0
    failed_api_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    web_search_calls: int = 0
    image_search_calls: int = 0
    web_search_requests: int = 0
    duration_ms: float = 0.0

    @property
    def cache_hit_rate(self) -> float:
        """综合前缀缓存命中率：缓存输入 token / 全部输入 token。"""

        return self.cached_tokens / self.prompt_tokens if self.prompt_tokens else 0.0

    @property
    def avg_duration_ms(self) -> float:
        calls = self.api_calls + self.failed_api_calls
        return self.duration_ms / calls if calls else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.day.isoformat(),
            "api_calls": self.api_calls,
            "failed_api_calls": self.failed_api_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cache_hit_rate": round(self.cache_hit_rate, 4),
            "web_search_calls": self.web_search_calls,
            "image_search_calls": self.image_search_calls,
            "web_search_requests": self.web_search_requests,
            "total_duration_ms": round(self.duration_ms, 2),
            "avg_duration_ms": round(self.avg_duration_ms, 2),
        }


def iter_usage_events(path: str | Path) -> Iterator[dict[str, Any]]:
    """逐行读取用量记录；文件不存在时视为空，坏行跳过。"""

    target = Path(path).expanduser()
    if not target.is_file():
        return
    with target.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(event, dict):
                yield event


def aggregate_usage(
    events: Iterator[dict[str, Any]],
    tz: tzinfo | None = None,
) -> tuple[list[DailyUsage], dict[str, Any]]:
    """按本地日期汇总 API 调用、token、缓存和搜索次数。"""

    local_tz = tz or datetime.now().astimezone().tzinfo
    buckets: dict[date, dict[str, int]] = {}

    for event in events:
        timestamp = event.get("ts")
        if not isinstance(timestamp, (int, float)) or timestamp <= 0:
            continue
        day = datetime.fromtimestamp(float(timestamp), local_tz).date()
        bucket = buckets.setdefault(
            day,
            {
                "api_calls": 0,
                "failed_api_calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
                "web_search_calls": 0,
                "image_search_calls": 0,
                "web_search_requests": 0,
                "duration_ms": 0.0,
            },
        )
        if event.get("ok", True):
            bucket["api_calls"] += 1
        else:
            bucket["failed_api_calls"] += 1
        prompt = _to_int(event.get("prompt_tokens"))
        completion = _to_int(event.get("completion_tokens"))
        bucket["prompt_tokens"] += prompt
        bucket["completion_tokens"] += completion
        bucket["total_tokens"] += _to_int(event.get("total_tokens")) or (
            prompt + completion
        )
        bucket["cached_tokens"] += _to_int(event.get("cached_tokens"))
        bucket["reasoning_tokens"] += _to_int(event.get("reasoning_tokens"))
        bucket["web_search_calls"] += _to_int(event.get("web_search_calls"))
        bucket["image_search_calls"] += _to_int(event.get("image_search_calls"))
        bucket["duration_ms"] += _to_float(event.get("duration_ms"))
        if event.get("web_search_requested"):
            bucket["web_search_requests"] += 1

    rows = [DailyUsage(day=day, **bucket) for day, bucket in sorted(buckets.items())]
    totals: dict[str, Any] = {
        "days": len(rows),
        "api_calls": sum(row.api_calls for row in rows),
        "failed_api_calls": sum(row.failed_api_calls for row in rows),
        "prompt_tokens": sum(row.prompt_tokens for row in rows),
        "completion_tokens": sum(row.completion_tokens for row in rows),
        "total_tokens": sum(row.total_tokens for row in rows),
        "cached_tokens": sum(row.cached_tokens for row in rows),
        "reasoning_tokens": sum(row.reasoning_tokens for row in rows),
        "web_search_calls": sum(row.web_search_calls for row in rows),
        "image_search_calls": sum(row.image_search_calls for row in rows),
        "web_search_requests": sum(row.web_search_requests for row in rows),
        "duration_ms": round(sum(row.duration_ms for row in rows), 2),
    }
    totals["cache_hit_rate"] = (
        round(totals["cached_tokens"] / totals["prompt_tokens"], 4)
        if totals["prompt_tokens"]
        else 0.0
    )
    total_calls = totals["api_calls"] + totals["failed_api_calls"]
    totals["avg_duration_ms"] = (
        round(totals["duration_ms"] / total_calls, 2) if total_calls else 0.0
    )
    return rows, totals


def _request_search_flags(kwargs: Mapping[str, Any]) -> tuple[bool, bool]:
    search = False
    image = False
    extra_body = kwargs.get("extra_body")
    if isinstance(extra_body, Mapping) and extra_body.get("enable_search"):
        search = True
    if kwargs.get("enable_search"):
        search = True
    tools = kwargs.get("tools")
    if isinstance(tools, (list, tuple)):
        for tool in tools:
            tool_type = str(_field(tool, "type", "") or "")
            if tool_type == "web_search" or tool_type.startswith("web_search"):
                search = True
            if tool_type == "image_search" or tool_type.startswith("image_search"):
                image = True
    return search, image


def _inject_tool_usage(kwargs: dict[str, Any]) -> None:
    """给 Chat Completions 的搜索请求补上 include_tool_usage。

    官方文档：设置 ``enable_search=true`` 后，``include_tool_usage=true`` 会让
    响应通过 ``usage.x_tools.search.count`` 返回实际搜索次数。
    """

    extra = kwargs.get("extra_body")
    if extra is None:
        body: dict[str, Any] = {}
    elif isinstance(extra, Mapping):
        body = dict(extra)
    else:
        return
    body.setdefault("include_tool_usage", True)
    kwargs["extra_body"] = body


class _MeteredCompletions:
    def __init__(self, target: Any) -> None:
        self._target = target

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)

    def create(self, *args: Any, **kwargs: Any) -> Any:
        search_requested, image_requested = _request_search_flags(kwargs)
        if search_requested:
            _inject_tool_usage(kwargs)
        model = str(kwargs.get("model") or "")
        started = time.perf_counter()
        try:
            response = self._target.create(*args, **kwargs)
        except Exception:
            duration = (time.perf_counter() - started) * 1000.0
            record_api_call(
                model=model,
                api="chat.completions",
                ok=False,
                duration_ms=duration,
                search_requested=search_requested,
                image_search_requested=image_requested,
            )
            raise
        duration = (time.perf_counter() - started) * 1000.0
        record_api_call(
            model=model,
            api="chat.completions",
            response=response,
            duration_ms=duration,
            search_requested=search_requested,
            image_search_requested=image_requested,
        )
        return response


class _MeteredChat:
    def __init__(self, target: Any) -> None:
        self._target = target
        self.completions = _MeteredCompletions(target.completions)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


class _MeteredResponses:
    def __init__(self, target: Any) -> None:
        self._target = target

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)

    def create(self, *args: Any, **kwargs: Any) -> Any:
        search_requested, image_requested = _request_search_flags(kwargs)
        model = str(kwargs.get("model") or "")
        started = time.perf_counter()
        try:
            response = self._target.create(*args, **kwargs)
        except Exception:
            duration = (time.perf_counter() - started) * 1000.0
            record_api_call(
                model=model,
                api="responses",
                ok=False,
                duration_ms=duration,
                search_requested=search_requested,
                image_search_requested=image_requested,
            )
            raise
        duration = (time.perf_counter() - started) * 1000.0
        record_api_call(
            model=model,
            api="responses",
            response=response,
            duration_ms=duration,
            search_requested=search_requested,
            image_search_requested=image_requested,
        )
        return response


class _MeteredClient:
    def __init__(self, target: Any) -> None:
        self._target = target
        self.chat = _MeteredChat(target.chat)
        self.responses = _MeteredResponses(target.responses)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


def wrap_openai_client(client: Any) -> Any:
    """包装 OpenAI 客户端，在每次 ``chat.completions.create``/``responses.create``
    返回后记录用量；其余属性和资源原样代理。"""

    return _MeteredClient(client)
