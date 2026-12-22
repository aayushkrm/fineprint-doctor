import pytest
from fastapi.testclient import TestClient

from app import sarvam_client
from app.main import app


@pytest.fixture(scope="module")
def cached_session():
    with TestClient(app) as client:
        created = client.post("/sessions/sample?mode=cached")
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["cached_demo"] is True
        yield client, body["session_id"]


def test_cached_demo_session_and_citations(cached_session):
    client, session_id = cached_session
    state = client.get(f"/sessions/{session_id}").json()
    assert state["status"] == "done"
    assert state["cached_demo"] is True
    assert state["total_impact_inr"] == "38269.80"
    assert any(f["rule_id"] == "R1" for f in state["findings"])
    doc_id = state["documents"][0]["id"]
    resp = client.get(f"/sessions/{session_id}/documents/{doc_id}/file")
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"


def test_cached_demo_qa_makes_no_api_calls(cached_session, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("API must not be called in cached demo mode")

    monkeypatch.setattr(sarvam_client, "chat", boom)
    monkeypatch.setattr(sarvam_client, "transcribe", boom)
    monkeypatch.setattr(sarvam_client, "speak", boom)
    client, session_id = cached_session
    resp = client.post("/text/ask", json={"session_id": session_id, "question": "kitna extra hai?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["cached_demo"] is True
    assert body["answer_text"]
    assert body["audio_wav_base64"]


def test_magic_byte_validation_rejects_renamed_file():
    with TestClient(app) as client:
        resp = client.post(
            "/sessions",
            files=[("files", ("fake.pdf", b"not a pdf at all", "application/pdf"))],
        )
    assert resp.status_code == 400
