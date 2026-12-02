"""Evaluate the ScaleDown direction classifier against realized 4-bar labels."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import scaledown_client  # noqa: E402

HERE = Path(__file__).resolve().parent
LABELS = [
    {"name": "up", "rubric": "Does the evidence point to the next four bars closing more than 0.5% higher?"},
    {"name": "down", "rubric": "Does the evidence point to the next four bars closing more than 0.5% lower?"},
    {"name": "flat", "rubric": "Does the evidence point to a move within 0.5% in either direction?"},
]


def macro_f1(truth: list[str], pred: list[str]) -> tuple[float, dict]:
    classes = ["up", "down", "flat"]
    per = {}
    for c in classes:
        tp = sum(1 for t, p in zip(truth, pred) if t == c and p == c)
        fp = sum(1 for t, p in zip(truth, pred) if t != c and p == c)
        fn = sum(1 for t, p in zip(truth, pred) if t == c and p != c)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per[c] = {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3), "support": sum(1 for t in truth if t == c)}
    return round(sum(v["f1"] for v in per.values()) / len(classes), 3), per


def main() -> None:
    samples = [json.loads(line) for line in (HERE / "samples.jsonl").read_text().splitlines() if line.strip()]
    truth, pred, failures = [], [], []
    for sample in samples:
        result = scaledown_client.classify(sample["input_text"], LABELS)
        label = (result or {}).get("top_label")
        if label not in ("up", "down", "flat"):
            failures.append(sample["id"])
            label = "flat"
        truth.append(sample["baseline_output"])
        pred.append(label)
    score, per = macro_f1(truth, pred)
    accuracy = round(sum(1 for t, p in zip(truth, pred) if t == p) / len(truth), 3)
    report = {
        "samples": len(samples),
        "accuracy": accuracy,
        "macro_f1": score,
        "per_class": per,
        "failures": failures,
        "confusion": {
            t: {p: sum(1 for a, b in zip(truth, pred) if a == t and b == p) for p in ("up", "down", "flat")}
            for t in ("up", "down", "flat")
        },
    }
    (HERE / "results.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
