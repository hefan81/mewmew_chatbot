"""AI 用量记录、缓存/搜索计数和客户端包装器测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from nbot import usage

TZ = timezone(timedelta(hours=8))


def _ts(day: int, hour: int = 12) -> float:
    return datetime(2026, 12, day, hour, tzinfo=TZ).timestamp()


def test_extract_usage_and_search_counts() -> None:
    chat_response = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            prompt_tokens_details=SimpleNamespace(cached_tokens=80),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=5),
            x_tools=SimpleNamespace(search=SimpleNamespace(count=2)),
        )
    )
    extracted = usage.extract_usage(chat_response)
    assert extracted == {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "total_tokens": 120,
        "cached_tokens": 80,
        "reasoning_tokens": 5,
    }
    assert usage.extract_search_counts(chat_response) == {
        "web_search_calls": 2,
        "image_search_calls": 0,
    }

    responses_payload = {
        "usage": {
            "input_tokens": 50,
            "output_tokens": 10,
            "input_tokens_details": {"cached_tokens": 20},
        },
        "output": [
            {"type": "web_search_call"},
            {"type": "web_search_call"},
            {"type": "message"},
        ],
        "tool_usage": {"web_search": {"num_requests": 3}, "image_search": {"num_requests": 1}},
    }
    assert usage.extract_usage(responses_payload) == {
        "prompt_tokens": 50,
        "completion_tokens": 10,
        "total_tokens": 60,
        "cached_tokens": 20,
        "reasoning_tokens": 0,
    }
    assert usage.extract_search_counts(responses_payload) == {
        "web_search_calls": 3,
        "image_search_calls": 1,
    }


def test_record_and_aggregate_usage(tmp_path) -> None:
    target = tmp_path / "metrics" / "usage.jsonl"
    response = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            prompt_tokens_details=SimpleNamespace(cached_tokens=80),
            x_tools=SimpleNamespace(search=SimpleNamespace(count=2)),
        )
    )
    assert usage.record_api_call(
        model="qwen3.8-flash",
        api="chat.completions",
        response=response,
        timestamp=_ts(17),
        path=target,
    )
    assert usage.record_api_call(
        model="qwen3.8-flash",
        api="responses",
        ok=False,
        timestamp=_ts(18),
        search_requested=True,
        path=target,
    )

    events = list(usage.iter_usage_events(target))
    assert len(events) == 2
    assert events[0]["cached_tokens"] == 80
    assert events[0]["web_search_calls"] == 2
    assert "messages" not in events[0]
    assert "openai_api_key" not in events[0]

    rows, totals = usage.aggregate_usage(iter(events), TZ)
    assert [row.day.isoformat() for row in rows] == ["2026-12-17", "2026-12-18"]
    assert rows[0].cache_hit_rate == 0.8
    assert rows[1].failed_api_calls == 1
    assert totals["api_calls"] == 1
    assert totals["failed_api_calls"] == 1
    assert totals["cached_tokens"] == 80
    assert totals["web_search_calls"] == 2
    assert totals["web_search_requests"] == 1
    assert totals["cache_hit_rate"] == 0.8


class _FakeCompletions:
    def __init__(self) -> None:
        self.kwargs = None
        self.should_fail = False

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.should_fail:
            raise RuntimeError("boom")
        return SimpleNamespace(
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
            )
        )


class _FakeResponses:
    def __init__(self) -> None:
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return {"output": []}


class _FakeClient:
    def __init__(self) -> None:
        self.completions = _FakeCompletions()
        self.chat = SimpleNamespace(completions=self.completions)
        self.responses = _FakeResponses()


def test_wrap_openai_client_records_and_injects_tool_usage(monkeypatch, tmp_path) -> None:
    recorded: list[dict] = []

    def fake_record(**kwargs):
        recorded.append(kwargs)
        return True

    monkeypatch.setattr(usage, "record_api_call", fake_record)
    fake = _FakeClient()
    wrapped = usage.wrap_openai_client(fake)

    response = wrapped.chat.completions.create(
        model="qwen3.8-flash",
        messages=[],
        extra_body={"enable_search": True},
    )
    assert fake.completions.kwargs["extra_body"]["include_tool_usage"] is True
    assert recorded[0]["api"] == "chat.completions"
    assert recorded[0]["response"] is response
    assert recorded[0]["search_requested"] is True

    wrapped.responses.create(model="qwen3.8-flash", input="hi", tools=[{"type": "web_search"}])
    assert recorded[1]["api"] == "responses"
    assert recorded[1]["search_requested"] is True
    assert fake.responses.kwargs["model"] == "qwen3.8-flash"

    fake.completions.should_fail = True
    with pytest.raises(RuntimeError, match="boom"):
        wrapped.chat.completions.create(model="qwen3.8-flash", messages=[])
    assert recorded[2]["ok"] is False


def test_record_api_call_swallows_write_errors(monkeypatch, tmp_path) -> None:
    target = tmp_path / "not-a-directory"
    target.write_text("x", encoding="utf-8")
    assert usage.record_api_call(
        model="qwen",
        api="chat.completions",
        path=target / "usage.jsonl",
    ) is False
