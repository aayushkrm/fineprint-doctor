"""Live eval runner: pipeline over the synthetic cases with Extract caching.

Sequential per plan; cache key = sha256(file bytes + schema JSON), stored in
eval/cache/<key>.json, so re-runs don't re-spend credits.
Run: .venv/bin/python eval/run_eval.py [--limit N] [--case-id ID ...]
"""
import argparse
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import findings as findings_module  # noqa: E402
from app.config import EXTRACT_INR_PER_PAGE  # noqa: E402
from app.metrics import stage_summary  # noqa: E402
from app.normalize import normalize_result  # noqa: E402
from app.sarvam_client import extract_document  # noqa: E402
from app.schemas import EXTRACT_SCHEMA  # noqa: E402

SCHEMA_JSON = json.dumps(EXTRACT_SCHEMA, sort_keys=True)


def _cache_paths(pdf_bytes):
    key = hashlib.sha256(pdf_bytes + SCHEMA_JSON.encode()).hexdigest()
    return HERE / "cache" / f"{key}.json"


def extract_cached(path):
    pdf = Path(path).read_bytes()
    cache_file = _cache_paths(pdf)
    if cache_file.exists():
        return json.loads(cache_file.read_text()), True
    outcome = extract_document(path)
    payload = {
        "job_id": outcome.job_id,
        "status": outcome.status,
        "result": outcome.result,
        "annotations": outcome.annotations,
        "pages_processed": outcome.pages_processed,
    }
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(payload))
    return payload, False


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _field_matches(field, expected, actual):
    exp_num, act_num = _num(expected), _num(actual)
    if exp_num is not None and act_num is not None:
        if "percent" in field:
            tolerance = Decimal("0.05")
        elif field.endswith("_inr") or field in ("tenure_months", "lock_in_months", "notice_period_days"):
            tolerance = Decimal("1") if field.endswith("_inr") else Decimal("0")
        else:
            tolerance = Decimal("0")
        return abs(exp_num - act_num) <= tolerance
    if isinstance(expected, str) and isinstance(actual, str):
        return expected.strip().lower() == actual.strip().lower()
    return expected == actual


def _prf(tp, fp, fn):
    precision = tp / (tp + fp) if (tp + fp) else (1.0 if fn == 0 else 0.0)
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return precision, recall, f1


def compare_case(case, field_values, predicted_findings):
    actual = {(fv.doc_id, fv.field): fv.value for fv in field_values}
    per_field = {}
    correct = total = 0
    for doc in case["docs"]:
        for field, expected in doc["fields"].items():
            total += 1
            ok = _field_matches(field, expected, actual.get((doc["filename"], field)))
            correct += int(ok)
            stats = per_field.setdefault(field, {"correct": 0, "total": 0})
            stats["total"] += 1
            stats["correct"] += int(ok)

    pred_counter = Counter(f.rule_id for f in predicted_findings)
    exp_counter = Counter(e["rule_id"] for e in case.get("expected_findings", []))
    matched_by_rule = {}
    for rule_id in set(pred_counter) | set(exp_counter):
        matched_by_rule[rule_id] = min(pred_counter.get(rule_id, 0), exp_counter.get(rule_id, 0))
    tp = sum(matched_by_rule.values())
    fp = sum(pred_counter.values()) - tp
    fn = sum(exp_counter.values()) - tp
    precision, recall, f1 = _prf(tp, fp, fn)

    impact_checked = impact_ok = 0
    for rule_id, matched in matched_by_rule.items():
        if not matched:
            continue
        exp_impacts = sorted(
            Decimal(str(e["impact_inr"])) for e in case.get("expected_findings", [])
            if e["rule_id"] == rule_id and e.get("impact_inr") is not None
        )
        pred_impacts = sorted(
            f.impact_inr for f in predicted_findings
            if f.rule_id == rule_id and f.impact_inr is not None
        )
        for exp_i, pred_i in zip(exp_impacts, pred_impacts):
            impact_checked += 1
            if abs(pred_i - exp_i) <= max(Decimal("1"), abs(exp_i) * Decimal("0.02")):
                impact_ok += 1

    return {
        "case_id": case["case_id"],
        "extraction": {"correct": correct, "total": total, "per_field": per_field},
        "findings": {
            "tp": tp, "fp": fp, "fn": fn,
            "precision": precision, "recall": recall, "f1": f1,
            "impact_checked": impact_checked, "impact_ok": impact_ok,
            "pred_rules": dict(pred_counter), "matched_by_rule": matched_by_rule,
        },
    }, matched_by_rule


def run_cases(limit=None, case_ids=None):
    ground = json.loads((HERE / "ground_truth.json").read_text())
    selected = [c for c in ground if not case_ids or c["case_id"] in case_ids]
    if limit is not None:
        selected = selected[:limit]

    per_rule = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    field_stats = defaultdict(lambda: {"correct": 0, "total": 0})
    spans, comparisons = [], []
    total_cost, total_tp, total_fp, total_fn = 0.0, 0, 0, 0

    for case in selected:
        all_fields, pages = [], 0
        for doc in case["docs"]:
            path = HERE / "cases" / case["case_id"] / doc["filename"]
            start = time.perf_counter()
            payload, _cached = extract_cached(path)
            spans.append({"stage": "extract", "duration_ms": (time.perf_counter() - start) * 1000})
            pages += int(payload.get("pages_processed") or 0)
            if payload.get("status") in ("completed", "partially_completed"):
                all_fields.extend(normalize_result(
                    doc["filename"], payload.get("result") or {},
                    payload.get("annotations") or {}, filename=doc["filename"],
                ))
        cost = pages * EXTRACT_INR_PER_PAGE
        total_cost += cost
        result = findings_module.assemble(all_fields)
        comparison, matched_by_rule = compare_case(case, all_fields, result.findings)
        comparison["extract_cost_inr"] = cost
        comparison["pages_processed"] = pages
        comparisons.append(comparison)

        pred_counter = Counter(f.rule_id for f in result.findings)
        exp_counter = Counter(e["rule_id"] for e in case.get("expected_findings", []))
        for rule_id in set(pred_counter) | set(exp_counter):
            tp_r = matched_by_rule.get(rule_id, 0)
            per_rule[rule_id]["tp"] += tp_r
            per_rule[rule_id]["fp"] += pred_counter.get(rule_id, 0) - tp_r
            per_rule[rule_id]["fn"] += exp_counter.get(rule_id, 0) - tp_r
        for field, stats in comparison["extraction"]["per_field"].items():
            field_stats[field]["correct"] += stats["correct"]
            field_stats[field]["total"] += stats["total"]
        total_tp += comparison["findings"]["tp"]
        total_fp += comparison["findings"]["fp"]
        total_fn += comparison["findings"]["fn"]
        print(
            f"{case['case_id']}: fields {comparison['extraction']['correct']}/{comparison['extraction']['total']} "
            f"P={comparison['findings']['precision']:.2f} R={comparison['findings']['recall']:.2f} "
            f"pred={dict(pred_counter)} cost=₹{cost:.2f}",
            flush=True,
        )

    precision, recall, f1 = _prf(total_tp, total_fp, total_fn)
    ext_total = sum(s["total"] for s in field_stats.values())
    ext_correct = sum(s["correct"] for s in field_stats.values())
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cases_run": len(selected),
        "cases_total": len(ground),
        "partial": len(selected) < len(ground),
        "overall": {"precision": precision, "recall": recall, "f1": f1, "tp": total_tp, "fp": total_fp, "fn": total_fn},
        "per_rule": {
            rule: {**stats, "precision": _prf(stats["tp"], stats["fp"], stats["fn"])[0],
                   "recall": _prf(stats["tp"], stats["fp"], stats["fn"])[1]}
            for rule, stats in sorted(per_rule.items())
        },
        "extraction_accuracy": {
            "overall": (ext_correct / ext_total if ext_total else None),
            "correct": ext_correct,
            "total": ext_total,
            "by_field": {
                field: {**stats, "accuracy": (stats["correct"] / stats["total"] if stats["total"] else None)}
                for field, stats in sorted(field_stats.items())
            },
        },
        "latency_ms": stage_summary(spans),
        "cost": {
            "total_extract_inr": round(total_cost, 2),
            "per_case_avg_inr": round(total_cost / len(selected), 2) if selected else 0,
        },
        "cases": comparisons,
    }
    (HERE / "report.json").write_text(json.dumps(report, indent=2))
    print(f"report: {HERE / 'report.json'}  overall P={precision:.2f} R={recall:.2f} F1={f1:.2f}")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--case-id", action="append", default=None)
    args = parser.parse_args()
    run_cases(limit=args.limit, case_ids=args.case_id)


if __name__ == "__main__":
    main()
