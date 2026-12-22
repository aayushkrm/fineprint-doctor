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


def test_page_image_pdf_and_jpg(session_with_file):
    import io
    import shutil

    from PIL import Image

    session_id, doc_id = session_with_file
    demo_pdf = config.BASE_DIR / "samples" / "demo" / "sanction_letter.pdf"
    if demo_pdf.exists():
        shutil.copy2(demo_pdf, config.get_outputs_dir() / session_id / "agreement.pdf")
        with TestClient(app) as client:
            resp = client.get(
                f"/sessions/{session_id}/documents/{doc_id}/page-image?page=1&bbox=0.1,0.1,0.5,0.5"
            )
        assert resp.status_code == 200
        assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"

    jpg_id = store.save_document(session_id, "note.jpg")
    img = Image.new("RGB", (400, 300), "white")
    img.save(config.get_outputs_dir() / session_id / "note.jpg", "JPEG")
    with TestClient(app) as client:
        resp = client.get(
            f"/sessions/{session_id}/documents/{jpg_id}/page-image?page=1&bbox=0.25,0.25,0.75,0.75"
        )
        assert resp.status_code == 200
        assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert client.get(
            f"/sessions/{session_id}/documents/{jpg_id}/page-image?page=2"
        ).status_code == 404
        assert client.get(
            f"/sessions/{session_id}/documents/{jpg_id}/page-image?page=1&bbox=0.9,0.9,0.1,0.1"
        ).status_code == 400
        assert client.get(
            f"/sessions/{session_id}/documents/{jpg_id}/page-image?page=1&bbox=a,b,c,d"
        ).status_code == 400
    shutil.rmtree(config.get_outputs_dir() / session_id, ignore_errors=True)


def test_favicon_204():
    with TestClient(app) as client:
        assert client.get("/favicon.ico").status_code == 204
