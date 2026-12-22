"""Latency spans: persisted via store, plus one structured JSON log line each."""
import json
import math
import time
from contextlib import contextmanager


def record_span(session_id, stage, duration_ms, meta=None):
    payload = {
        "session_id": session_id,
        "stage": stage,
        "ms": round(float(duration_ms), 3),
        "meta": meta or {},
    }
    try:
        from . import store

        store.record_span(session_id, stage, duration_ms, payload["meta"])
    except Exception:
        pass  # metrics must never crash the pipeline
    print(json.dumps(payload, default=str), flush=True)


@contextmanager
def timed_span(session_id, stage, meta=None):
    meta = meta if meta is not None else {}
    start = time.perf_counter()
    try:
        yield meta
    finally:
        record_span(session_id, stage, (time.perf_counter() - start) * 1000, meta)


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, math.ceil(q * len(ordered)) - 1)
    return ordered[idx]


def stage_summary(spans):
    groups = {}
    for span in spans or []:
        stage = span.get("stage", "")
        group = "extract" if stage.startswith("extract") else stage
        groups.setdefault(group, []).append(float(span.get("duration_ms") or 0))
    return {
        stage: {
            "count": len(values),
            "p50_ms": percentile(values, 0.50),
            "p95_ms": percentile(values, 0.95),
        }
        for stage, values in groups.items()
    }
