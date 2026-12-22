import base64

import pytest
from fastapi.testclient import TestClient

from app import sarvam_client, store, voice
from app.normalize import FieldValue, Source
from app.rules import evaluate


def _state():
    return {
        "documents": [{"id": "a1", "doc_type": "loan_agreement", "filename": "loan_agreement.pdf"}],
        "field_values": [
            {"doc_id": "a1", "field": "lender_name", "value": "Test Bank", "status": "ok",
             "confidence": 0.97, "sources": [{"page_num": 1, "filename": "loan_agreement.pdf"}]},
            {"doc_id": "a1", "field": "interest_rate_percent_per_annum", "value": 14, "status": "ok",
             "confidence": 0.98, "sources": [{"page_num": 3, "filename": "loan_agreement.pdf"}]},
        ],
        "findings": [{"rule_id": "R1", "severity": "high", "title": "Interest rate differs",
                      "detail": "14% vs 11.5%", "impact_inr": "38269.80", "citations": [], "lender_question": "Confirm rate?"}],
        "total_impact_inr": "38269.80",
        "lender_questions": ["Confirm rate?"],
    }


def test_context_and_keyterms():
    state = _state()
    context = voice.build_context(state)
    assert context["field_values"][1]["doc_type"] == "loan_agreement"
    assert context["field_values"][1]["pages"] == [3]
    terms = voice.keyterms_from_state(state)
    assert terms[0] == "Test Bank"
    assert "EMI" in terms
    assert len(terms) <= 50


def test_answer_question_uses_conversations_model_and_context(monkeypatch):
    captured = {}

    def fake_chat(messages, model=None, **kwargs):
        captured["messages"] = messages
        captured["model"] = model
        return "Agreement ke page 3 par 14% likha hai."

    monkeypatch.setattr(voice.sarvam, "chat", fake_chat)
    answer = voice.answer_question(_state(), "Kya mujhe sign karna chahiye?")
    assert answer.startswith("Agreement ke page 3")
    assert captured["model"] == "sarvam-105b-conversations"
    assert "only from" in captured["messages"][0]["content"]
    assert "R1" in captured["messages"][0]["content"]


def test_split_text_for_tts_limit():
    long_text = " ".join(["Yeh ek lamba jawab hai."] * 200)
    chunks = sarvam_client._split_text(long_text, limit=2000)
    assert len(chunks) > 1
    assert all(len(c) <= 2000 for c in chunks)


@pytest.fixture
def session_with_findings(tmp_path, monkeypatch):
    monkeypatch.setenv("FINPRINT_DB_PATH", str(tmp_path / "voice.db"))
    session_id = store.create_session()
    doc_id = store.save_document(session_id, "loan_agreement.pdf")
    fields = [
        FieldValue(doc_id, "loan_agreement", "document_type", "loan_agreement", 0.99,
                   [Source("loan_agreement.pdf", 1, None)], "ok"),
        FieldValue(doc_id, "loan_agreement", "lender_name", "Test Bank", 0.97,
                   [Source("loan_agreement.pdf", 1, None)], "ok"),
        FieldValue(doc_id, "loan_agreement", "interest_rate_percent_per_annum", 14, 0.98,
                   [Source("loan_agreement.pdf", 3, None)], "ok"),
    ]
    store.save_fields(doc_id, fields)
    store.save_findings(session_id, evaluate(fields))
    return session_id


def test_text_ask_endpoint_mocked(session_with_findings, monkeypatch):
    from app.main import app

    monkeypatch.setattr(sarvam_client, "chat", lambda messages, model=None, **kw: "Page 3 par 14% hai; lender se confirm karein.")
    monkeypatch.setattr(sarvam_client, "speak", lambda text, **kw: b"RIFF-fake-wav")
    with TestClient(app) as client:
        resp = client.post("/text/ask", json={"session_id": session_with_findings, "question": "Kya mujhe sign karna chahiye?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["transcript"] == "Kya mujhe sign karna chahiye?"
    assert "14%" in body["answer_text"]
    assert base64.b64decode(body["audio_wav_base64"]) == b"RIFF-fake-wav"
    assert "llm_qa" in body["spans_ms"] and "tts" in body["spans_ms"]


def test_voice_ask_endpoint_mocked_and_partial_failure(session_with_findings, monkeypatch):
    from app.main import app

    monkeypatch.setattr(sarvam_client, "transcribe", lambda audio, keyterms=None: "Kya mujhe sign karna chahiye?")
    monkeypatch.setattr(sarvam_client, "chat", lambda messages, model=None, **kw: "Jawab hai.")
    monkeypatch.setattr(sarvam_client, "speak", lambda text, **kw: b"RIFF-fake-wav")
    with TestClient(app) as client:
        resp = client.post(
            "/voice/ask",
            data={"session_id": session_with_findings},
            files={"audio": ("q.wav", b"fake-audio-bytes", "audio/wav")},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["transcript"] == "Kya mujhe sign karna chahiye?"
    assert body["spans_ms"].get("stt") is not None

    def boom(text, **kw):
        raise RuntimeError("tts down")

    monkeypatch.setattr(sarvam_client, "speak", boom)
    with TestClient(app) as client:
        resp = client.post("/text/ask", json={"session_id": session_with_findings, "question": "hello?"})
    body = resp.json()
    assert body["error_stage"] == "tts"
    assert body["answer_text"] == "Jawab hai."  # partial result preserved
    assert body["audio_wav_base64"] is None
