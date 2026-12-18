"""评测框架与安全回归测试。"""

from __future__ import annotations

import hashlib
import json

import pytest

from eval import runner
from eval.adapters import TASK_SPECS
from eval.metrics import compute_metrics
from eval.runner import EvalError, evaluate, load_cases, main, render_markdown, run_cases


def _write_dataset(path, cases):
    path.write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n",
        encoding="utf-8",
    )
    return path


def test_exact_metric():
    assert compute_metrics("exact", ["a", "b"], ["a", "c"]) == {"accuracy": 0.5}


def test_binary_metric_confusion_and_rates():
    metrics = compute_metrics("binary", [True, True, False, False], [True, False, True, False])
    assert metrics["accuracy"] == 0.5
    assert metrics["precision"] == 0.5
    assert metrics["recall"] == 0.5
    assert metrics["f1"] == 0.5
    assert metrics["confusion"] == {"tp": 1, "fp": 1, "tn": 1, "fn": 1}


def test_binary_metric_rejects_non_bool():
    with pytest.raises(TypeError):
        compute_metrics("binary", [1, 0], [True, False])


def test_multiclass_metric_macro_f1():
    metrics = compute_metrics("multiclass", ["cat", "cat", "dog"], ["cat", "dog", "dog"])
    assert metrics["accuracy"] == 0.6667
    assert metrics["macro_f1"] == 0.6667
    assert metrics["per_class"][json.dumps("cat")]["support"] == 2
    assert metrics["confusion"][json.dumps("cat")][json.dumps("dog")] == 1


def test_list_metric_set_scores_and_order_match():
    metrics = compute_metrics("list", [["a", "b"], ["x"]], [["b", "a"], ["x", "y"]])
    assert metrics["exact_match"] == 0.0
    assert metrics["set_precision"] == 0.75
    assert metrics["set_recall"] == 1.0
    assert metrics["set_f1"] == 0.8571


def test_unknown_metric_raises():
    with pytest.raises(ValueError):
        compute_metrics("unknown", [1], [1])


def test_load_cases_rejects_invalid_rows(tmp_path):
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(EvalError, match="不存在"):
        load_cases(missing)

    malformed = tmp_path / "malformed.jsonl"
    malformed.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(EvalError, match="JSON 解析失败"):
        load_cases(malformed)

    duplicate = _write_dataset(
        tmp_path / "duplicate.jsonl",
        [
            {"id": "same", "task": "strip_bot_prefix", "input": {"text": "喵喵：a"}, "expected": "a"},
            {"id": "same", "task": "strip_bot_prefix", "input": {"text": "喵喵：b"}, "expected": "b"},
        ],
    )
    with pytest.raises(EvalError, match="重复"):
        load_cases(duplicate)

    unknown = _write_dataset(
        tmp_path / "unknown.jsonl",
        [{"id": "u1", "task": "no_such_task", "input": {}, "expected": True}],
    )
    with pytest.raises(EvalError, match="未知任务"):
        load_cases(unknown)

    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(EvalError, match="为空"):
        load_cases(empty)


def test_run_cases_wraps_task_exceptions(monkeypatch):
    monkeypatch.setitem(
        TASK_SPECS,
        "_boom",
        {
            "group": "临时",
            "title": "boom",
            "description": "test",
            "metric": "exact",
            "run": lambda case: (_ for _ in ()).throw(RuntimeError("炸了")),
        },
    )
    case = {"id": "b1", "task": "_boom", "input": {}, "expected": None}
    with pytest.raises(EvalError, match="执行失败"):
        run_cases([case])


def test_dataset_covers_every_task_and_is_reproducible():
    cases = load_cases(runner.DEFAULT_DATASET)
    assert len(cases) >= 200
    assert {case["task"] for case in cases} == set(TASK_SPECS)

    report = evaluate()
    assert report["summary"]["total_cases"] == len(cases)
    assert report["summary"]["tasks"] == len(TASK_SPECS)
    assert report["summary"]["passed_cases"] + report["summary"]["failed_cases"] == len(cases)
    expected_sha = hashlib.sha256(runner.DEFAULT_DATASET.read_bytes()).hexdigest()
    assert report["dataset"]["sha256"] == expected_sha
    assert report["dataset"]["cases"] == len(cases)
    json.dumps(report, ensure_ascii=False)


def test_markdown_report_contains_summary_and_escaping(tmp_path):
    dataset = _write_dataset(
        tmp_path / "dataset.jsonl",
        [
            {
                "id": "x1",
                "task": "strip_bot_prefix",
                "input": {"text": "<tag>|喵喵：a"},
                "expected": "a",
            }
        ],
    )
    report = evaluate(dataset)
    markdown = render_markdown(report)
    assert "# mewmew_chatbot 评测报告" in markdown
    assert "## 总览" in markdown
    assert "strip_bot_prefix" in markdown
    assert "## 复现方式" in markdown
    assert "&lt;tag&gt;" in markdown
    assert "&#124;" in markdown


def test_cli_writes_reports_and_honors_threshold(tmp_path):
    output_dir = tmp_path / "reports"
    passing = _write_dataset(
        tmp_path / "passing.jsonl",
        [{"id": "p1", "task": "strip_bot_prefix", "input": {"text": "喵喵：你好"}, "expected": "你好"}],
    )
    assert (
        main(
            [
                "--dataset",
                str(passing),
                "--output-dir",
                str(output_dir),
                "--fail-under",
                "1.0",
                "--quiet",
            ]
        )
        == 0
    )
    assert (output_dir / "latest.json").is_file()
    assert (output_dir / "latest.md").is_file()
    saved = json.loads((output_dir / "latest.json").read_text(encoding="utf-8"))
    assert saved["summary"]["overall_accuracy"] == 1.0

    failing = _write_dataset(
        tmp_path / "failing.jsonl",
        [{"id": "f1", "task": "strip_bot_prefix", "input": {"text": "喵喵：你好"}, "expected": "不对"}],
    )
    assert (
        main(
            [
                "--dataset",
                str(failing),
                "--output-dir",
                str(output_dir),
                "--fail-under",
                "1.0",
                "--quiet",
            ]
        )
        == 1
    )

    invalid = tmp_path / "invalid.jsonl"
    invalid.write_text("{", encoding="utf-8")
    assert main(["--dataset", str(invalid), "--output-dir", str(output_dir), "--quiet"]) == 2


@pytest.mark.parametrize(
    "url",
    [
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://localhost/",
    ],
)
def test_non_public_urls_are_rejected(url):
    from plugins.darling_chat.ai_client import is_public_http_url

    assert is_public_http_url(url) is False


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/path",
        "http://8.8.8.8/",
        "http://[2001:4860:4860::8888]/",
    ],
)
def test_public_urls_are_allowed(url):
    from plugins.darling_chat.ai_client import is_public_http_url

    assert is_public_http_url(url) is True
