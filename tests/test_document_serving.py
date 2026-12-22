import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, store
from app.main import app


@pytest.fixture
def session_with_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FINPRINT_DB_PATH", str(tmp_path / "docs.db"))
    session_id = store.create_session()
    doc_id = store.save_document(session_id, "agreement.pdf")
    session_dir = config.get_outputs_dir() / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "agreement.pdf").write_bytes(b"%PDF-1.4 fake-for-test")
    yield session_id, doc_id
    shutil.rmtree(session_dir, ignore_errors=True)


def test_document_file_served(session_with_file):
    session_id, doc_id = session_with_file
    with TestClient(app) as client:
        resp = client.get(f"/sessions/{session_id}/documents/{doc_id}/file")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content == b"%PDF-1.4 fake-for-test"


def test_document_file_404s(session_with_file):
    session_id, doc_id = session_with_file
    with TestClient(app) as client:
        assert client.get(f"/sessions/{session_id}/documents/does-not-exist/file").status_code == 404
        assert client.get(f"/sessions/no-such-session/documents/{doc_id}/file").status_code == 404
        assert client.get("/sessions/%2E%2E/documents/x/file").status_code in (404, 422)


def test_favicon_204():
    with TestClient(app) as client:
        assert client.get("/favicon.ico").status_code == 204
