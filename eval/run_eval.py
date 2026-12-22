"""Live eval runner: pipeline over the synthetic cases with Extract caching.

Sequential per plan; cache key = sha256(file bytes + schema JSON), stored in
eval/cache/<key>.json, so re-runs don't re-spend credits.
Run: .venv/bin/python eval/run_eval.py [--limit N] [--case-id ID ...]
"""
import argparse
import hashlib
import json
import os
import subprocess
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


class CacheMiss(Exception):
    pass


def extract_cached(path, cached_only=False):
    pdf = Path(path).read_bytes()
    cache_file = _cache_paths(pdf)
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text()), True
        except (OSError, json.JSONDecodeError):
            pass  # corrupt cache treated as a miss, recomputed below
    if cached_only:
        raise CacheMiss(f"no cached extraction for {path}")
    outcome = extract_document(path)
    payload = {
        "job_id": outcome.job_id,
        "status": outcome.status,
        "result": outcome.result,
        "annotations": outcome.annotations,
        "pages_processed": outcome.pages_processed,
    }
    # Only cache successes (a transient failure must never be reused forever),
    # written atomically via a per-process temp file + os.replace. Language/mode
    # are the extract_document defaults ("en-IN"/"basic"), fixed for this runner.
    if outcome.status in ("completed", "partially_completed"):
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_name(f"{cache_file.stem}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload))
        os.replace(tmp, cache_file)
    return payload, False


def _git_sha():
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10
        ).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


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


def _messy_cases():
    truth_path = ROOT / "samples" / "messy" / "ground_truth_messy.json"
    if not truth_path.exists():
        return []
    truth = json.loads(truth_path.read_text())
    expected = {
        "multipage_loan_agreement.pdf": [],
        "photo_rent_receipt.jpg": [{"rule_id": "R11", "impact_inr": None}],
    }
    cases = []
    for filename, fields in truth.items():
        cases.append({
            "case_id": f"messy_{Path(filename).stem}",
            "docs": [{"filename": filename, "type": fields.get("document_type", "unknown"), "fields": fields}],
            "expected_findings": expected.get(filename, []),
            "_dir": str(ROOT / "samples" / "messy"),
            "style": "messy",
        })
    return cases


def run_cases(limit=None, case_ids=None, cached_only=False, out_name="report.json", include_messy=True, fresh=False):
    ground = json.loads((HERE / "ground_truth.json").read_text())
    if include_messy:
        ground = ground + _messy_cases()
    selected = [c for c in ground if not case_ids or c["case_id"] in case_ids]
    if limit is not None:
        selected = selected[:limit]

    per_rule = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    field_stats = defaultdict(lambda: {"correct": 0, "total": 0})
    spans, comparisons, failed_cases = [], [], []
    total_cost, total_tp, total_fp, total_fn = 0.0, 0, 0, 0
    cache_hits = cache_misses = 0

    # Checkpoint/resume: per-case JSONL appended as cases complete, so a crash
    # loses at most the in-flight case. --fresh discards it.
    checkpoint_path = HERE / (Path(out_name).stem + ".checkpoint.jsonl")
    completed_ids = set()
    if fresh and checkpoint_path.exists():
        checkpoint_path.unlink()
    if checkpoint_path.exists():
        for line in checkpoint_path.read_text().splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            comp = entry.get("comparison") or {}
            case_id = entry.get("case_id") or comp.get("case_id")
            if not case_id or case_id in completed_ids:
                continue
            if case_ids and case_id not in case_ids:
                continue
            completed_ids.add(case_id)
            comparisons.append(comp)
            total_cost += float(comp.get("extract_cost_inr") or 0)
            f = comp.get("findings", {})
            total_tp += int(f.get("tp") or 0)
            total_fp += int(f.get("fp") or 0)
            total_fn += int(f.get("fn") or 0)
            pred = f.get("pred_rules") or {}
            matched = f.get("matched_by_rule") or {}
            expected = entry.get("expected_rules") or {}
            for rule_id in set(pred) | set(matched) | set(expected):
                tp_r = int(matched.get(rule_id, 0))
                per_rule[rule_id]["tp"] += tp_r
                per_rule[rule_id]["fp"] += int(pred.get(rule_id, 0)) - tp_r
                per_rule[rule_id]["fn"] += int(expected.get(rule_id, 0)) - tp_r
            for field, stats in (comp.get("extraction", {}).get("per_field") or {}).items():
                field_stats[field]["correct"] += int(stats.get("correct") or 0)
                field_stats[field]["total"] += int(stats.get("total") or 0)
        if completed_ids:
            print(f"resuming: {len(completed_ids)} cases loaded from checkpoint", flush=True)

    for case in selected:
        if case["case_id"] in completed_ids:
            continue
        all_fields, pages = [], 0
        case_error = None
        for doc in case["docs"]:
            base = Path(case["_dir"]) if case.get("_dir") else HERE / "cases" / case["case_id"]
            path = base / doc["filename"]
            start = time.perf_counter()
            try:
                payload, was_cached = extract_cached(path, cached_only=cached_only)
            except CacheMiss as exc:
                case_error = f"cache miss: {exc}"
                break
            except Exception as exc:  # per-case isolation: one failure never kills the run
                case_error = f"{type(exc).__name__}: {exc}"
                print(f"{case['case_id']}: FAILED {case_error}", flush=True)
                break
            if was_cached:
                cache_hits += 1
            else:
                cache_misses += 1
                spans.append({"stage": "extract", "duration_ms": (time.perf_counter() - start) * 1000})
            pages += int(payload.get("pages_processed") or 0)
            if payload.get("status") in ("completed", "partially_completed"):
                all_fields.extend(normalize_result(
                    doc["filename"], payload.get("result") or {},
                    payload.get("annotations") or {}, filename=doc["filename"],
                ))
        if case_error:
            failed_cases.append({"case_id": case["case_id"], "error": case_error})
            continue
        cost = pages * EXTRACT_INR_PER_PAGE
        total_cost += cost
        result = findings_module.assemble(all_fields)
        comparison, matched_by_rule = compare_case(case, all_fields, result.findings)
        comparison["extract_cost_inr"] = cost
        comparison["pages_processed"] = pages
        comparisons.append(comparison)
        with checkpoint_path.open("a") as fh:
            fh.write(json.dumps({
                "case_id": case["case_id"], "comparison": comparison,
                "expected_rules": dict(Counter(e["rule_id"] for e in case.get("expected_findings", []))),
            }) + "\n")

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
    ran = len(comparisons)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provenance": {
            "schema_sha256": hashlib.sha256(SCHEMA_JSON.encode()).hexdigest(),
            "git_sha": _git_sha(),
            "cached_only": cached_only,
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            "latency_note": "extract latency includes only non-cached (live) extractions",
        },
        "failed_cases": failed_cases,
        "cases_run": ran,
        "cases_selected": len(selected),
        "cases_total": len(ground),
        "partial": bool(failed_cases) or cached_only or ran < len(selected) or len(selected) < len(ground),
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
            "per_case_avg_inr": round(total_cost / ran, 2) if ran else 0,
        },
        "cases": comparisons,
    }
    out_path = HERE / out_name
    out_path.write_text(json.dumps(report, indent=2))
    print(f"report: {out_path}  overall P={precision:.2f} R={recall:.2f} F1={f1:.2f} ran={ran} failed={len(failed_cases)}")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--case-id", action="append", default=None)
    parser.add_argument("--cached-only", action="store_true", help="never call the API; skip uncached documents")
    parser.add_argument("--out", default="report.json")
    parser.add_argument("--no-messy", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="discard checkpoint and start over")
    args = parser.parse_args()
    run_cases(
        limit=args.limit, case_ids=args.case_id, cached_only=args.cached_only,
        out_name=args.out, include_messy=not args.no_messy, fresh=args.fresh,
    )


if __name__ == "__main__":
    main()
