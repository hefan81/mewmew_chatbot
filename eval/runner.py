"""运行评测数据集，生成 JSON 与 Markdown 报告。"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import platform
import shutil
import subprocess
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .adapters import TASK_SPECS
from .metrics import compute_metrics

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = PROJECT_ROOT / "eval" / "dataset.jsonl"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "eval" / "reports"


class EvalError(RuntimeError):
    """数据集或评测运行错误。"""


def load_cases(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        raise EvalError(f"数据集不存在: {path}")
    cases: List[Dict[str, Any]] = []
    seen_ids = set()
    with path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as exc:
                raise EvalError(f"{path}:{lineno} JSON 解析失败: {exc}") from exc
            if not isinstance(case, dict):
                raise EvalError(f"{path}:{lineno} 每条用例必须是 JSON 对象")
            for key in ("id", "task", "input", "expected"):
                if key not in case:
                    raise EvalError(f"{path}:{lineno} 缺少字段 {key!r}")
            case_id = str(case["id"])
            if case_id in seen_ids:
                raise EvalError(f"{path}:{lineno} 用例 id 重复: {case_id}")
            seen_ids.add(case_id)
            if case["task"] not in TASK_SPECS:
                raise EvalError(f"{path}:{lineno} 未知任务: {case['task']}")
            if not isinstance(case["input"], dict):
                raise EvalError(f"{path}:{lineno} input 必须是 JSON 对象")
            cases.append(case)
    if not cases:
        raise EvalError(f"数据集为空: {path}")
    return cases


def run_cases(cases: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for case in cases:
        spec = TASK_SPECS[case["task"]]
        try:
            actual = spec["run"](case)
        except Exception as exc:  # noqa: BLE001
            raise EvalError(f"用例 {case['id']} 执行失败: {exc}") from exc
        expected = case["expected"]
        if spec["metric"] == "binary":
            passed = bool(expected) == bool(actual)
        else:
            passed = expected == actual
        results.append(
            {
                "id": case["id"],
                "task": case["task"],
                "input": case["input"],
                "expected": expected,
                "actual": actual,
                "passed": passed,
            }
        )
    return results


def _git_info() -> Dict[str, Any]:
    if shutil.which("git") is None:
        return {"commit": None, "dirty": None}
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=PROJECT_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return {"commit": commit, "dirty": bool(status.strip())}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def build_report(dataset_path: Path, cases: Sequence[Dict[str, Any]], results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_task: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    for name in TASK_SPECS:
        subset = [result for result in results if result["task"] == name]
        if subset:
            by_task[name] = subset

    tasks: Dict[str, Any] = {}
    for name, subset in by_task.items():
        spec = TASK_SPECS[name]
        metrics = compute_metrics(
            spec["metric"],
            [r["expected"] for r in subset],
            [r["actual"] for r in subset],
        )
        passed = sum(r["passed"] for r in subset)
        tasks[name] = {
            "group": spec["group"],
            "title": spec["title"],
            "description": spec["description"],
            "metric": spec["metric"],
            "cases": len(subset),
            "passed": passed,
            "failed": len(subset) - passed,
            **metrics,
            "errors": [r for r in subset if not r["passed"]],
        }

    groups: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    for task in tasks.values():
        group = groups.setdefault(task["group"], {"tasks": 0, "cases": 0, "passed": 0})
        group["tasks"] += 1
        group["cases"] += task["cases"]
        group["passed"] += task["passed"]
    for group in groups.values():
        group["accuracy"] = round(group["passed"] / group["cases"], 4) if group["cases"] else 0.0

    total = len(results)
    passed = sum(r["passed"] for r in results)
    task_accuracies = [task["accuracy"] for task in tasks.values()]
    summary = {
        "total_cases": total,
        "passed_cases": passed,
        "failed_cases": total - passed,
        "overall_accuracy": round(passed / total, 4) if total else 0.0,
        "macro_task_accuracy": round(sum(task_accuracies) / len(task_accuracies), 4) if task_accuracies else 0.0,
        "tasks": len(tasks),
        "groups": groups,
    }
    data = dataset_path.read_bytes()
    report = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "git": _git_info(),
        "dataset": {
            "path": _display_path(dataset_path),
            "sha256": hashlib.sha256(data).hexdigest(),
            "cases": len(cases),
        },
        "summary": summary,
        "tasks": tasks,
    }
    return report


def evaluate(dataset_path: Path = DEFAULT_DATASET) -> Dict[str, Any]:
    cases = load_cases(dataset_path)
    results = run_cases(cases)
    return build_report(dataset_path, cases, results)


def _short_json(value: Any, limit: int = 180) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _md_code(value: Any) -> str:
    escaped = html.escape(_short_json(value)).replace("|", "&#124;")
    return f"<code>{escaped}</code>"


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def render_markdown(report: Dict[str, Any]) -> str:
    summary = report["summary"]
    git = report["git"]
    dataset = report["dataset"]
    dirty = {True: "（工作区有未提交改动）", False: "", None: "（未知）"}[git["dirty"]]
    commit = git["commit"] or "未知"
    lines: List[str] = [
        "# mewmew_chatbot 评测报告",
        "",
        "> 本报告由 `python -m eval` 自动生成。评测覆盖确定性决策层，不调用任何模型或网络服务。",
        "",
        f"- 生成时间（UTC）：{report['generated_at']}",
        f"- Python：{report['environment']['python']}",
        f"- Git：`{commit}`{dirty}",
        f"- 数据集：`{dataset['path']}`（{dataset['cases']} 条用例，SHA-256 `{dataset['sha256']}`）",
        "",
        "## 总览",
        "",
        "| 指标 | 值 |",
        "| --- | --- |",
        f"| 用例总数 | {summary['total_cases']} |",
        f"| 通过 / 失败 | {summary['passed_cases']} / {summary['failed_cases']} |",
        f"| 总体准确率 | {_pct(summary['overall_accuracy'])} |",
        f"| 任务宏平均准确率 | {_pct(summary['macro_task_accuracy'])} |",
        "",
        "### 能力组",
        "",
        "| 能力组 | 任务数 | 用例数 | 准确率 |",
        "| --- | --- | --- | --- |",
    ]
    for group, values in summary["groups"].items():
        lines.append(
            f"| {group} | {values['tasks']} | {values['cases']} | {_pct(values['accuracy'])} |"
        )
    lines.extend(
        [
            "",
            "### 任务",
            "",
            "| 任务 ID | 名称 | 能力组 | 用例 | 准确率 | 失败 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for name, task in report["tasks"].items():
        lines.append(
            f"| `{name}` | {task['title']} | {task['group']} | {task['cases']} | "
            f"{_pct(task['accuracy'])} | {task['failed']} |"
        )

    lines.extend(["", "## 任务明细", ""])
    for name, task in report["tasks"].items():
        lines.extend(
            [
                f"### {task['title']}（`{name}`）",
                "",
                f"- 能力组：{task['group']}；指标：`{task['metric']}`；通过：{task['passed']}/{task['cases']}",
                f"- 说明：{task['description']}",
            ]
        )
        if task["metric"] == "binary":
            confusion = task["confusion"]
            lines.append(
                f"- Precision {task['precision']:.4f} / Recall {task['recall']:.4f} / "
                f"F1 {task['f1']:.4f}；TP={confusion['tp']} FP={confusion['fp']} "
                f"TN={confusion['tn']} FN={confusion['fn']}"
            )
        elif task["metric"] == "multiclass":
            lines.append(f"- Macro F1：{task['macro_f1']:.4f}")
            labels = list(task["per_class"])
            lines.append("")
            lines.append("| 标签 | Precision | Recall | F1 | 样例数 |")
            lines.append("| --- | --- | --- | --- | --- |")
            for label in labels:
                values = task["per_class"][label]
                lines.append(
                    f"| `{label}` | {values['precision']:.4f} | {values['recall']:.4f} | "
                    f"{values['f1']:.4f} | {values['support']} |"
                )
            lines.append("")
            lines.append("混淆矩阵（行=期望，列=预测）：")
            lines.append("")
            lines.append("| 期望 \\ 预测 | " + " | ".join(f"`{label}`" for label in labels) + " |")
            lines.append("| --- | " + " | ".join("---" for _ in labels) + " |")
            for actual_label in labels:
                row = task["confusion"][actual_label]
                lines.append(
                    f"| `{actual_label}` | "
                    + " | ".join(str(row[pred_label]) for pred_label in labels)
                    + " |"
                )
            lines.append("")
        elif task["metric"] == "list":
            lines.append(
                f"- 集合 P/R/F1：{task['set_precision']:.4f} / {task['set_recall']:.4f} / "
                f"{task['set_f1']:.4f}；顺序精确匹配：{_pct(task['exact_match'])}"
            )
        if task["errors"]:
            lines.extend(["", "失败样例（最多 10 条，完整数据见 JSON 报告）：", ""])
            lines.append("| 用例 | 输入 | 期望 | 实际 |")
            lines.append("| --- | --- | --- | --- |")
            for error in task["errors"][:10]:
                lines.append(
                    f"| `{error['id']}` | {_md_code(error['input'])} | "
                    f"{_md_code(error['expected'])} | {_md_code(error['actual'])} |"
                )
        lines.append("")

    all_errors = [
        (name, error)
        for name, task in report["tasks"].items()
        for error in task["errors"]
    ]
    lines.extend(["## 失败样例汇总", ""])
    if not all_errors:
        lines.append("无。")
    else:
        lines.append(
            f"共 {len(all_errors)} 条，以下展示前 50 条；完整数据保存在 JSON 报告的 `tasks.*.errors` 中。"
        )
        lines.append("")
        lines.append("| 任务 | 用例 | 输入 | 期望 | 实际 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for name, error in all_errors[:50]:
            lines.append(
                f"| `{name}` | `{error['id']}` | {_md_code(error['input'])} | "
                f"{_md_code(error['expected'])} | {_md_code(error['actual'])} |"
            )

    lines.extend(
        [
            "",
            "## 复现方式",
            "",
            "```bash",
            "python -m eval",
            "python -m eval --fail-under 0.95",
            "```",
            "",
            "评测范围、指标定义、数据集扩展方式和当前已知局限见 `docs/EVAL.md`。",
            "",
        ]
    )
    return "\n".join(lines)


def write_report(report: Dict[str, Any], output_dir: Path) -> Dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "latest.json"
    markdown_path = output_dir / "latest.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    return {"json": json_path, "markdown": markdown_path}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval",
        description="运行 mewmew_chatbot 离线评测并生成 JSON/Markdown 报告",
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="JSONL 数据集路径")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_REPORT_DIR, help="报告输出目录")
    parser.add_argument(
        "--fail-under",
        type=float,
        default=None,
        help="总体准确率低于该阈值时以退出码 1 结束（例如 0.95）",
    )
    parser.add_argument("--quiet", action="store_true", help="不输出控制台摘要")
    args = parser.parse_args(argv)
    try:
        report = evaluate(args.dataset)
        paths = write_report(report, args.output_dir)
    except EvalError as exc:
        print(f"评测失败: {exc}", file=sys.stderr)
        return 2

    summary = report["summary"]
    if not args.quiet:
        print(
            f"评测完成: {summary['passed_cases']}/{summary['total_cases']} 通过 "
            f"({_pct(summary['overall_accuracy'])})"
        )
        print(f"任务宏平均准确率: {_pct(summary['macro_task_accuracy'])}")
        print(f"Markdown 报告: {paths['markdown']}")
        print(f"JSON 报告: {paths['json']}")
        failed_tasks = [
            f"{name} ({task['failed']})"
            for name, task in report["tasks"].items()
            if task["failed"]
        ]
        if failed_tasks:
            print("有失败的任务: " + ", ".join(failed_tasks))
    if args.fail_under is not None and summary["overall_accuracy"] < args.fail_under:
        print(
            f"准确率 {_pct(summary['overall_accuracy'])} 低于阈值 {_pct(args.fail_under)}",
            file=sys.stderr,
        )
        return 1
    return 0
