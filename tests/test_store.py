import json
from pathlib import Path

from app import store
from app.normalize import normalize_result
from app.rules import evaluate

FIXTURE = Path(__file__).parent / "fixtures" / "sample_extract.json"


def test_store_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("FINPRINT_DB_PATH", str(tmp_path / "test.db"))
    payload = json.loads(FIXTURE.read_text())

    session_id = store.create_session()
    doc_id = store.save_document(session_id, "sample.pdf")
    store.update_document(doc_id, job_id="job-1", doc_type="sanction_letter",
                          pages_processed=1, extract_cost_inr=1.0, status="done")
    fields = normalize_result(doc_id, payload["result"], payload["annotations"], filename="sample.pdf")
    store.save_fields(doc_id, fields)
    found = evaluate(fields)
    store.save_findings(session_id, found)
    store.record_span(session_id, "extract:sample.pdf", 123.4, {"pages": 1})
    store.update_session(session_id, status="done", explanation={"headline": "test"})

    state = store.get_session_state(session_id)
    assert state["id"] == session_id
    assert state["status"] == "done"
    assert state["explanation"] == {"headline": "test"}
    assert state["documents"][0]["job_id"] == "job-1"
    assert state["documents"][0]["status"] == "done"
    principal = [f for f in state["field_values"] if f["field"] == "principal_amount_inr"][0]
    assert principal["value"] == 500000
    emi_fv = [f for f in state["field_values"] if f["field"] == "emi_inr"][0]
    assert emi_fv["value"] is None
    assert state["spans"][0]["stage"] == "extract:sample.pdf"
    assert state["spans"][0]["meta"] == {"pages": 1}
    # Fixture sanction letter: interest is low-confidence (0.55) -> R10 needs_check, no R1 crash.
    assert any(f["rule_id"] == "R10" for f in state["findings"])
    assert store.get_session_state("does-not-exist") is None


def test_claim_session_is_atomic_and_save_fields_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("FINPRINT_DB_PATH", str(tmp_path / "claim.db"))
    session_id = store.create_session()
    assert store.claim_session(session_id) is True
    assert store.claim_session(session_id) is False  # already running
    store.update_session(session_id, status="failed")
    assert store.claim_session(session_id) is True  # failed sessions are retryable

    doc_id = store.save_document(session_id, "x.pdf")
    payload = json.loads(FIXTURE.read_text())
    fields = normalize_result(doc_id, payload["result"], payload["annotations"], filename="x.pdf")
    store.save_fields(doc_id, fields)
    store.save_fields(doc_id, fields)  # retry must replace, not duplicate
    state = store.get_session_state(session_id)
    assert len(state["field_values"]) == len(fields)


def test_latest_eval_report_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("FINPRINT_DB_PATH", str(tmp_path / "test.db"))
    # eval/report.json may or may not exist in the repo; just ensure no crash and sane type.
    report = store.latest_eval_report()
    assert report is None or isinstance(report, dict)
