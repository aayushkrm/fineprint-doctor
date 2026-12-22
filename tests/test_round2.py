import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import config, sarvam_client, store
from app.main import app, run_pipeline


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "round2.db"
    monkeypatch.setenv("FINPRINT_DB_PATH", str(path))
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-real")
    return path


def test_stale_reset_only_reclaims_old_claims(db):
    sid = store.create_session()
    assert store.claim_session(sid)
    assert store.reset_stale_running(max_age_seconds=1800) == 0  # fresh claim survives
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE sessions SET claimed_at='2000-01-01T00:00:00+00:00' WHERE id=?", (sid,))
    conn.commit()
    conn.close()
    assert store.reset_stale_running(max_age_seconds=1800) == 1
    assert store.get_session(sid)["status"] == "failed"


def test_delete_session_endpoint_removes_rows_and_files(db):
    sid = store.create_session()
    doc_id = store.save_document(sid, "doc.pdf")
    session_dir = config.get_outputs_dir() / sid
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "doc.pdf").write_bytes(b"%PDF-1.4 x")
    try:
        with TestClient(app) as client:
            resp = client.delete(f"/sessions/{sid}")
            assert resp.status_code == 200
            assert client.get(f"/sessions/{sid}").status_code == 404
            assert client.delete(f"/sessions/{sid}").status_code == 404
        assert not session_dir.exists()
        assert store.list_documents(sid) == []
    finally:
        import shutil

        shutil.rmtree(session_dir, ignore_errors=True)


def test_status_endpoint_is_lightweight(db):
    sid = store.create_session()
    store.save_document(sid, "a.pdf")
    with TestClient(app) as client:
        resp = client.get(f"/sessions/{sid}/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending"
    assert body["documents"][0]["filename"] == "a.pdf"
    assert "findings" not in body and "field_values" not in body


class _FakeDocAI:
    def __init__(self):
        self.extract_calls = 0
        self.polls = 0

    def extract(self, **kwargs):
        self.extract_calls += 1
        return SimpleNamespace(job_id="job-123")

    def get_status(self, job_id):
        self.polls += 1
        if self.polls == 1:
            err = RuntimeError("busy")
            err.status_code = 503
            raise err
        return SimpleNamespace(status="completed")

    def get_results(self, job_id):
        return SimpleNamespace(
            result={"document_type": "sanction_letter"},
            annotations={},
            usage=SimpleNamespace(pages_processed=1),
        )


def test_extract_resumes_and_survives_transient_poll_error(tmp_path, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-real")
    monkeypatch.setattr(config, "EXTRACT_POLL_INTERVAL_S", 0.01)
    fake = _FakeDocAI()
    monkeypatch.setattr(sarvam_client, "get_client", lambda: SimpleNamespace(doc_ai=fake))
    target = tmp_path / "d.pdf"
    target.write_bytes(b"%PDF-1.4 fake")
    seen = []
    out = sarvam_client.extract_document(target, on_job=seen.append)
    assert out.status == "completed"
    assert seen == ["job-123"]  # job persisted immediately after submit
    assert fake.extract_calls == 1

    fake2 = _FakeDocAI()

    def boom(*a, **k):
        raise AssertionError("must not re-submit when resuming")

    fake2.extract = boom
    fake2.polls = 5  # skip the transient failure branch
    monkeypatch.setattr(sarvam_client, "get_client", lambda: SimpleNamespace(doc_ai=fake2))
    resumed = sarvam_client.extract_document(target, existing_job_id="job-123")
    assert resumed.status == "completed"
    assert resumed.job_id == "job-123"


def test_pipeline_double_run_does_not_reextract(db, monkeypatch):
    monkeypatch.setattr(config, "EXTRACT_POLL_INTERVAL_S", 0.01)
    sid = store.create_session()
    doc_id = store.save_document(sid, "sanction_letter.pdf")
    session_dir = config.get_outputs_dir() / sid
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "sanction_letter.pdf").write_bytes(b"%PDF-1.4 fake")
    calls = {"extract": 0}

    def fake_extract(path, **kwargs):
        calls["extract"] += 1
        if kwargs.get("on_job"):
            kwargs["on_job"]("job-fake")
        return sarvam_client.ExtractOutcome(
            job_id="job-fake", status="completed",
            result={
                "document_type": "sanction_letter", "lender_name": "Test Bank",
                "principal_amount_inr": 500000, "interest_rate_percent_per_annum": 11.5,
                "tenure_months": 60, "emi_inr": 10996.30,
            },
            annotations={}, pages_processed=1,
        )

    monkeypatch.setattr(sarvam_client, "extract_document", fake_extract)
    monkeypatch.setattr(
        sarvam_client, "chat",
        lambda messages, model=None, **kw: '{"headline":"h","explanation_hinglish":"e","lender_questions":[]}',
    )
    try:
        first = run_pipeline(sid)
        assert first["status"] == "done"
        assert calls["extract"] == 1
        second = run_pipeline(sid)
        assert second["status"] == "done"
        assert calls["extract"] == 1  # idempotent: no duplicate spend
        assert second["documents"][0]["job_id"] == "job-fake"
        assert isinstance(doc_id, str)
    finally:
        import shutil

        shutil.rmtree(session_dir, ignore_errors=True)
