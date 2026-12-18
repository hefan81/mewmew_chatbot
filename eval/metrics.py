"""评测指标：精确匹配、二分类、多分类和列表集合指标。"""

from __future__ import annotations

import json
from typing import Any, Dict, List


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def _label(value: Any) -> str:
    """把任意标签转成稳定、可排序的字符串。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _round(value: float) -> float:
    return round(value, 4)


def compute_metrics(kind: str, expected: List[Any], actual: List[Any]) -> Dict[str, Any]:
    if kind == "exact":
        passed = sum(e == a for e, a in zip(expected, actual))
        total = len(expected)
        return {"accuracy": _round(_ratio(passed, total))}

    if kind == "binary":
        for value in expected + actual:
            if not isinstance(value, bool):
                raise TypeError(f"binary task expects bool labels, got {value!r}")
        tp = sum(e and a for e, a in zip(expected, actual))
        fp = sum((not e) and a for e, a in zip(expected, actual))
        tn = sum((not e) and (not a) for e, a in zip(expected, actual))
        fn = sum(e and (not a) for e, a in zip(expected, actual))
        precision = _ratio(tp, tp + fp)
        recall = _ratio(tp, tp + fn)
        f1 = _ratio(2 * precision * recall, precision + recall)
        total = len(expected)
        return {
            "accuracy": _round(_ratio(tp + tn, total)),
            "precision": _round(precision),
            "recall": _round(recall),
            "f1": _round(f1),
            "confusion": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        }

    if kind == "multiclass":
        y_true = [_label(value) for value in expected]
        y_pred = [_label(value) for value in actual]
        labels = sorted(set(y_true) | set(y_pred))
        total = len(expected)
        correct = sum(t == p for t, p in zip(y_true, y_pred))
        per_class: Dict[str, Dict[str, Any]] = {}
        macro_f1 = 0.0
        for label in labels:
            tp = sum(t == label and p == label for t, p in zip(y_true, y_pred))
            fp = sum(t != label and p == label for t, p in zip(y_true, y_pred))
            fn = sum(t == label and p != label for t, p in zip(y_true, y_pred))
            precision = _ratio(tp, tp + fp)
            recall = _ratio(tp, tp + fn)
            f1 = _ratio(2 * precision * recall, precision + recall)
            support = y_true.count(label)
            per_class[label] = {
                "precision": _round(precision),
                "recall": _round(recall),
                "f1": _round(f1),
                "support": support,
            }
            macro_f1 += f1
        macro_f1 = _ratio(macro_f1, len(labels))
        confusion = {
            actual_label: {pred_label: 0 for pred_label in labels} for actual_label in labels
        }
        for t, p in zip(y_true, y_pred):
            confusion[t][p] += 1
        return {
            "accuracy": _round(_ratio(correct, total)),
            "macro_f1": _round(macro_f1),
            "per_class": per_class,
            "confusion": confusion,
        }

    if kind == "list":
        exact = sum(list(e) == list(a) for e, a in zip(expected, actual))
        total = len(expected)
        tp = fp = fn = 0
        for e, a in zip(expected, actual):
            e_set, a_set = set(e), set(a)
            tp += len(e_set & a_set)
            fp += len(a_set - e_set)
            fn += len(e_set - a_set)
        precision = _ratio(tp, tp + fp)
        recall = _ratio(tp, tp + fn)
        f1 = _ratio(2 * precision * recall, precision + recall)
        return {
            "accuracy": _round(_ratio(exact, total)),
            "exact_match": _round(_ratio(exact, total)),
            "set_precision": _round(precision),
            "set_recall": _round(recall),
            "set_f1": _round(f1),
        }

    raise ValueError(f"unknown metric kind: {kind}")
