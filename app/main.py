"""FinePrint Doctor API. Endpoints per BUILD_PLAN §7."""
import base64
import json
import re
import shutil
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config, findings as findings_module, metrics, normalize, prompts, sarvam_client, store, voice
from .findings import FindingsResult
from .rules import Finding
from .schemas import AskTextRequest

config.load_env()


from contextlib import asynccontextmanager


@asynccontextmanager
async def _lifespan(_app):
    try:
        store.reset_stale_running()
    except Exception:
        pass
    yield


app = FastAPI(title="FinePrint Doctor", lifespan=_lifespan)
STATIC_DIR = config.BASE_DIR / "static"
DEMO_DIR = config.BASE_DIR / "samples" / "demo"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


_RATE_BUCKETS = defaultdict(deque)
_RATE_LIMIT = 60  # expensive POSTs per IP per minute (demo guardrail; add real auth before public use)


def _rate_limit(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    bucket = _RATE_BUCKETS[ip]
    while bucket and now - bucket[0] > 60:
        bucket.popleft()
    if len(bucket) >= _RATE_LIMIT:
        raise HTTPException(429, "Too many requests. Please wait a minute and retry.")
    bucket.append(now)


async def _read_limited(upload: UploadFile, limit_bytes: int):
    chunks, total = [], 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit_bytes:
            raise HTTPException(413, f"File too large (max {limit_bytes // (1024 * 1024)} MB).")
        chunks.append(chunk)
    return b"".join(chunks)


def _sdk_version():
    try:
        from importlib.metadata import version

        return version("sarvamai")
    except Exception:
        return "unknown"


@app.get("/health")
def health():
    config.load_env()
    return {
        "ok": True,
        "db_ok": store.ping(),
        "sarvam_key_present": config.sarvam_key_present(),
        "sdk_version": _sdk_version(),
        "counters": dict(metrics.COUNTERS),
    }


def _count_pdf_pages(data):
    matches = re.findall(rb"/Type\s*/Page(?![s])", data)
    if matches:
        return len(matches)
    counts = [int(x) for x in re.findall(rb"/Count\s+(\d+)", data)]
    return max(counts) if counts else 1


def _page_count(filename, data):
    if Path(filename).suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader

            import io

            return len(PdfReader(io.BytesIO(data)).pages)
        except Exception:
            return _count_pdf_pages(data)
    return 1


def _magic_ok(suffix, data):
    if suffix == ".pdf":
        return data[:5] == b"%PDF-"
    if suffix in (".jpg", ".jpeg"):
        return data[:2] == b"\xff\xd8"
    if suffix == ".png":
        return data[:8] == b"\x89PNG\r\n\x1a\n"
    return False


def _validate_uploads(items):
    if not items:
        raise HTTPException(400, "No files uploaded.")
    if len(items) > config.MAX_FILES:
        raise HTTPException(400, f"Maximum {config.MAX_FILES} files per session.")
    for filename, data in items:
        suffix = Path(filename).suffix.lower()
        if suffix not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(400, f"Unsupported file type '{suffix or '(none)'}'. Use PDF, JPG or PNG.")
        if len(data) == 0:
            raise HTTPException(400, f"'{filename}' is empty.")
        if len(data) > config.MAX_FILE_BYTES:
            raise HTTPException(400, f"'{filename}' is too large (max {config.MAX_FILE_BYTES // (1024 * 1024)} MB).")
        if not _magic_ok(suffix, data):
            raise HTTPException(400, f"'{filename}' content does not match its file type.")
        if _page_count(filename, data) > config.MAX_PAGES_PER_FILE:
            raise HTTPException(400, f"'{filename}' has more than {config.MAX_PAGES_PER_FILE} pages.")


def _unique_name(filename, used):
    name = Path(filename).name or "document.pdf"
    if name not in used:
        used.add(name)
        return name
    stem, suffix = Path(name).stem, Path(name).suffix
    i = 2
    while f"{stem}({i}){suffix}" in used:
        i += 1
    unique = f"{stem}({i}){suffix}"
    used.add(unique)
    return unique


def _create_session_from_items(items):
    _validate_uploads(items)
    session_id = store.create_session()
    session_dir = config.get_outputs_dir() / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    used, doc_ids = set(), []
    for filename, data in items:
        unique = _unique_name(filename, used)
        (session_dir / unique).write_bytes(data)
        doc_ids.append(store.save_document(session_id, unique))
    return {"session_id": session_id, "document_ids": doc_ids, "status": "pending"}


@app.post("/sessions")
async def create_session(request: Request, files: list[UploadFile] = File(...)):
    _rate_limit(request)
    items = [
        ((f.filename or "document.pdf"), await _read_limited(f, config.MAX_FILE_BYTES))
        for f in files
    ]
    return _create_session_from_items(items)


def _finish_pipeline(session_id, all_fields, failures):
    """Shared tail: rules -> persist findings -> narration -> done."""
    result = findings_module.assemble(all_fields)
    finding_objs = list(result.findings)
    for doc_id, error in failures:
        filename = error.get("filename", "") if isinstance(error, dict) else ""
        message = error.get("message", "") if isinstance(error, dict) else str(error)
        finding_objs.append(
            Finding(
                "EXTRACT", "needs_check", "A document could not be read", message, None,
                [{"doc_id": doc_id or "", "field": "", "page_num": None, "filename": filename}],
                "Please share a clearer copy of this document.",
            )
        )
    finding_objs.sort(key=lambda f: findings_module.SEVERITY_RANK.get(f.severity, 99))
    finding_objs.sort(
        key=lambda f: f.impact_inr if f.impact_inr is not None else Decimal("-Infinity"),
        reverse=True,
    )
    total = sum(
        (f.impact_inr for f in finding_objs
         if f.severity in ("high", "medium") and f.impact_inr is not None),
        Decimal("0"),
    )
    result = FindingsResult(finding_objs, total, findings_module.template_questions(finding_objs))
    store.save_findings(session_id, finding_objs)

    start = time.perf_counter()
    explanation, source = prompts.analyze_findings(result, all_fields, sarvam_client.chat)
    if source == "template":
        metrics.inc_counter("llm_fallback")
    metrics.record_span(session_id, "llm_analysis", (time.perf_counter() - start) * 1000, {"source": source})
    store.update_session(session_id, status="done", explanation=explanation)
    return explanation


def _run_cached_demo(session_id):
    """Populate a sample session from samples/demo/extract_cached.json (no API calls)."""
    cache_path = DEMO_DIR / "extract_cached.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    all_fields = []
    for doc in store.list_documents(session_id):
        entry = cache.get(doc["filename"])
        if not entry:
            store.update_document(doc["id"], status="failed")
            continue
        fields = normalize.normalize_result(
            doc["id"], entry.get("result") or {}, entry.get("annotations") or {}, filename=doc["filename"]
        )
        store.save_fields(doc["id"], fields)
        doc_type = (entry.get("result") or {}).get("document_type") or ""
        store.update_document(
            doc["id"], job_id="cached-demo", doc_type=doc_type if isinstance(doc_type, str) else "",
            pages_processed=int(entry.get("pages_processed") or 1), extract_cost_inr=0.0, status="done",
        )
        all_fields.extend(fields)
    result = findings_module.assemble(all_fields)
    store.save_findings(session_id, result.findings)
    explanation = prompts.template_explanation(result)
    explanation["_cached_demo"] = True
    store.update_session(session_id, status="done", explanation=explanation)


@app.post("/sessions/sample")
def create_sample_session(request: Request, mode: str = "live"):
    _rate_limit(request)
    pdfs = sorted(DEMO_DIR.glob("*.pdf"))[: config.MAX_FILES]
    if not pdfs:
        raise HTTPException(404, "Sample documents not found. Run eval/generate_docs.py first.")
    session_id = store.create_session()
    session_dir = config.get_outputs_dir() / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    doc_ids = []
    for pdf in pdfs:
        shutil.copy2(pdf, session_dir / pdf.name)
        doc_ids.append(store.save_document(session_id, pdf.name))
    if mode == "cached":
        _run_cached_demo(session_id)
        return {"session_id": session_id, "document_ids": doc_ids, "status": "done", "cached_demo": True}
    return {"session_id": session_id, "document_ids": doc_ids, "status": "pending", "cached_demo": False}


def _state_or_404(session_id):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    state["metrics"] = metrics.stage_summary(state.get("spans", []))
    state["cost_total_inr"] = round(
        sum(float(d.get("extract_cost_inr") or 0) for d in state.get("documents", [])), 2
    )
    state["cached_demo"] = bool(
        isinstance(state.get("explanation"), dict) and state["explanation"].get("_cached_demo")
    )
    return state


@app.get("/sessions/{session_id}")
def get_session(session_id: str):
    return _state_or_404(session_id)


@app.get("/sessions/{session_id}/status")
def session_status(session_id: str):
    """Lightweight polling endpoint: status + per-document progress only."""
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    return {
        "id": state["id"],
        "status": state["status"],
        "cached_demo": bool(
            isinstance(state.get("explanation"), dict) and state["explanation"].get("_cached_demo")
        ),
        "documents": [
            {"id": d["id"], "filename": d["filename"], "status": d.get("status"), "doc_type": d.get("doc_type")}
            for d in state.get("documents", [])
        ],
    }


@app.delete("/sessions/{session_id}")
def delete_session(session_id: str, request: Request):
    _rate_limit(request)
    if not store.delete_session(session_id):
        raise HTTPException(404, "Session not found.")
    import shutil as _shutil

    target = (config.get_outputs_dir() / session_id).resolve()
    if target.parent == config.get_outputs_dir().resolve():
        _shutil.rmtree(target, ignore_errors=True)
    return {"deleted": True, "session_id": session_id}


def _resolve_session_doc(session_id, doc_id):
    if store.get_session(session_id) is None:
        raise HTTPException(404, "Session not found.")
    doc = next((d for d in store.list_documents(session_id) if d["id"] == doc_id), None)
    if doc is None:
        raise HTTPException(404, "Document not found in this session.")
    path = _doc_path(session_id, doc["filename"]).resolve()
    allowed_roots = [(config.get_outputs_dir() / session_id).resolve(), DEMO_DIR.resolve()]
    if not path.exists() or not any(path.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(404, "Document file not found.")
    return doc, path


@app.get("/sessions/{session_id}/documents/{doc_id}/file")
def document_file(session_id: str, doc_id: str):
    """Serve an uploaded/sample document so citation chips can open its source page."""
    _doc, path = _resolve_session_doc(session_id, doc_id)
    media_types = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
    return FileResponse(
        path,
        media_type=media_types.get(path.suffix.lower(), "application/octet-stream"),
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.get("/sessions/{session_id}/documents/{doc_id}/page-image")
def document_page_image(session_id: str, doc_id: str, page: int = 1, bbox: str = ""):
    """Render one source page with the cited region boxed (bbox_norm 0..1)."""
    if page < 1:
        raise HTTPException(400, "page must be >= 1.")
    box = None
    if bbox:
        parts = bbox.split(",")
        if len(parts) != 4:
            raise HTTPException(400, "bbox must be x1,y1,x2,y2.")
        try:
            vals = [float(p) for p in parts]
        except ValueError:
            raise HTTPException(400, "bbox values must be numbers.")
        if not all(0.0 <= v <= 1.0 for v in vals) or vals[2] <= vals[0] or vals[3] <= vals[1]:
            raise HTTPException(400, "bbox must be normalized 0..1 with x2>x1 and y2>y1.")
        box = vals
    _doc, path = _resolve_session_doc(session_id, doc_id)
    suffix = path.suffix.lower()
    from io import BytesIO

    from PIL import Image, ImageDraw

    if suffix == ".pdf":
        import pymupdf

        doc_pdf = pymupdf.open(str(path))
        if page > len(doc_pdf):
            raise HTTPException(404, "Page not found in document.")
        pix = doc_pdf[page - 1].get_pixmap(matrix=pymupdf.Matrix(2, 2))
        img = Image.open(BytesIO(pix.tobytes("png"))).convert("RGB")
    elif suffix in (".jpg", ".jpeg", ".png"):
        if page != 1:
            raise HTTPException(404, "Page not found in document.")
        img = Image.open(path).convert("RGB")
    else:
        raise HTTPException(400, "Unsupported document type for page preview.")
    if box:
        w, h = img.size
        rect = [box[0] * w, box[1] * h, box[2] * w, box[3] * h]
        draw = ImageDraw.Draw(img)
        for off in range(3):
            draw.rectangle([rect[0] - off, rect[1] - off, rect[2] + off, rect[3] + off], outline=(220, 38, 38))
    out = BytesIO()
    img.save(out, format="PNG")
    return Response(content=out.getvalue(), media_type="image/png", headers={"X-Content-Type-Options": "nosniff"})


def _doc_path(session_id, filename):
    # Session files only: samples are copied into the session dir at creation,
    # so there is no cross-session demo fallback to leak another session's file.
    return config.get_outputs_dir() / session_id / filename


import hashlib as _hashlib
import threading as _threading

_EXTRACT_SEM = _threading.BoundedSemaphore(6)
_HASH_CACHE = {}
_HASH_LOCK = _threading.Lock()


def _extract_one(session_id, doc_row):
    doc_id, filename = doc_row["id"], doc_row["filename"]
    acquired = False
    try:
        path = _doc_path(session_id, filename)
        digest = _hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else None
        with _HASH_LOCK:
            cached = _HASH_CACHE.get(digest) if digest else None
        with metrics.timed_span(session_id, f"extract:{filename}") as meta:
            if cached is not None:
                outcome = sarvam_client.ExtractOutcome(
                    job_id=cached["job_id"], status=cached["status"], result=cached["result"],
                    annotations=cached["annotations"], pages_processed=cached["pages_processed"],
                )
                meta["cache"] = "hash-hit"
            else:
                if not _EXTRACT_SEM.acquire(timeout=10):
                    return doc_id, [], {"filename": filename, "message": f"Server busy extracting {filename}. Please retry in a moment."}
                acquired = True
                existing = doc_row.get("job_id")
                outcome = sarvam_client.extract_document(
                    path,
                    on_job=lambda jid: store.update_document(doc_id, job_id=jid),
                    existing_job_id=existing if existing and existing != "cached-demo" else None,
                )
                if outcome.status in ("completed", "partially_completed") and digest:
                    with _HASH_LOCK:
                        _HASH_CACHE[digest] = {
                            "job_id": outcome.job_id, "status": outcome.status, "result": outcome.result,
                            "annotations": outcome.annotations, "pages_processed": outcome.pages_processed,
                        }
            meta.update({"job_id": outcome.job_id, "status": outcome.status, "pages": outcome.pages_processed})
        if outcome.status == "timeout":
            metrics.inc_counter("extract_timeout")
        elif outcome.status not in ("completed", "partially_completed"):
            metrics.inc_counter("extract_error")
        cost = round(outcome.pages_processed * config.EXTRACT_INR_PER_PAGE, 2)
        doc_type = outcome.result.get("document_type") or ""
        completed = outcome.status in ("completed", "partially_completed")
        store.update_document(
            doc_id, job_id=outcome.job_id, doc_type=doc_type if isinstance(doc_type, str) else "",
            pages_processed=outcome.pages_processed, extract_cost_inr=cost,
            status="done" if completed else "failed",
        )
        if not completed:
            return doc_id, [], {"filename": filename, "message": f"Extraction did not complete for {filename}. Please share a clearer copy."}
        fields = normalize.normalize_result(doc_id, outcome.result, outcome.annotations, filename=filename)
        store.save_fields(doc_id, fields)
        return doc_id, fields, None
    except Exception as exc:
        print(f"extract failed doc={doc_id} file={filename} error={type(exc).__name__}: {exc}", flush=True)
        try:
            store.update_document(doc_id, status="failed")
        except Exception:
            pass
        return doc_id, [], {"filename": filename, "message": f"Extraction failed for {filename}. Please share a clearer copy."}
    finally:
        if acquired:
            _EXTRACT_SEM.release()


def _fields_from_store(session_id, doc_id):
    from .normalize import FieldValue, Source

    fields = []
    for row in store.list_field_values(session_id):
        if row.get("doc_id") != doc_id:
            continue
        fields.append(FieldValue(
            doc_id=doc_id,
            doc_type=row.get("doc_type") or "unknown",
            field=row.get("field", ""),
            value=row.get("value"),
            confidence=float(row.get("confidence") or 0),
            sources=[
                Source(s.get("filename", ""), s.get("page_num"), s.get("bbox_norm"))
                for s in (row.get("sources") or []) if isinstance(s, dict)
            ],
            status=row.get("status", "missing"),
        ))
    return fields


def run_pipeline(session_id):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    if state["status"] in ("running", "done"):
        return state
    if not store.claim_session(session_id):
        return store.get_session_state(session_id)
    try:
        with metrics.timed_span(session_id, "pipeline_total"):
            docs = store.list_documents(session_id)
            all_fields, failures = [], []
            # Retry safety: reuse already-extracted documents, spend only on the rest.
            pending = []
            for doc in docs:
                if doc.get("status") == "done":
                    all_fields.extend(_fields_from_store(session_id, doc["id"]))
                else:
                    pending.append(doc)
            if pending:
                with ThreadPoolExecutor(max_workers=min(3, len(pending))) as pool:
                    futures = {pool.submit(_extract_one, session_id, d): d for d in pending}
                    for future in as_completed(futures):
                        doc_id, fields, error = future.result()
                        all_fields.extend(fields)
                        if error:
                            failures.append((doc_id, error))
            _finish_pipeline(session_id, all_fields, failures)
        return store.get_session_state(session_id)
    except Exception:
        try:
            store.update_session(session_id, status="failed")
        except Exception:
            pass
        raise


@app.post("/sessions/{session_id}/run")
def run_session(session_id: str, request: Request, background_tasks: BackgroundTasks):
    _rate_limit(request)
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    if state["status"] == "running":
        return {"session_id": session_id, "status": "running"}
    if state["status"] == "done":
        return {"session_id": session_id, "status": "done"}
    background_tasks.add_task(run_pipeline, session_id)
    return {"session_id": session_id, "status": "running"}


def _normalize_question(text):
    cleaned = re.sub(r"[^\w\s]", " ", (text or "")).lower()
    return re.sub(r"\s+", " ", cleaned).strip()


def _cached_qa_answer(question=None):
    meta_path = DEMO_DIR / "voice_cached.json"
    wav_path = DEMO_DIR / "voice_answer.wav"
    if not meta_path.exists() or not wav_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text())
        canned_transcript = meta.get("transcript", "")
        # Text questions are compared honestly: a different question must not
        # silently receive the canned answer. Audio clips cannot be compared
        # without STT (0 credits), so they fall through to the canned pair.
        if question and _normalize_question(question) != _normalize_question(canned_transcript):
            return {
                "transcript": question,
                "answer_text": (
                    "Yeh cached demo hai — sirf is pre-recorded sawal ka jawab uplabdh hai: "
                    f"“{canned_transcript}” Live sawal ke liye API credits chahiye."
                ),
                "audio_wav_base64": None,
                "spans_ms": {},
                "cached_demo": True,
            }
        return {
            "transcript": canned_transcript,
            "answer_text": meta.get("answer_text", ""),
            "audio_wav_base64": base64.b64encode(wav_path.read_bytes()).decode(),
            "spans_ms": {},
            "cached_demo": True,
        }
    except Exception:
        return None


def _run_qa(session_id, question=None, audio_bytes=None):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    cached = _cached_qa_answer(question) if (
        isinstance(state.get("explanation"), dict) and state["explanation"].get("_cached_demo")
    ) else None
    if cached is not None:
        return cached

    transcript = question or ""
    answer, audio_b64, error_stage = "", None, None
    spans_ms = {}

    if audio_bytes is not None:
        start = time.perf_counter()
        try:
            with metrics.timed_span(session_id, "stt") as meta:
                transcript = voice.transcribe_audio(audio_bytes, state)
                meta["chars"] = len(transcript)
        except Exception:
            error_stage = "stt"
        spans_ms["stt"] = round((time.perf_counter() - start) * 1000, 1)

    if error_stage is None:
        start = time.perf_counter()
        try:
            with metrics.timed_span(session_id, "llm_qa"):
                answer = voice.answer_question(state, transcript)
        except Exception:
            error_stage = "llm"
        spans_ms["llm_qa"] = round((time.perf_counter() - start) * 1000, 1)

    if error_stage is None:
        start = time.perf_counter()
        try:
            with metrics.timed_span(session_id, "tts"):
                wav = voice.speak_text(answer)
                audio_b64 = base64.b64encode(wav).decode()
        except Exception:
            error_stage = "tts"
        spans_ms["tts"] = round((time.perf_counter() - start) * 1000, 1)

    result = {
        "transcript": transcript,
        "answer_text": answer,
        "audio_wav_base64": audio_b64,
        "spans_ms": spans_ms,
    }
    if error_stage:
        result["error_stage"] = error_stage
    return result


@app.post("/voice/ask")
async def voice_ask(request: Request, session_id: str = Form(...), audio: UploadFile = File(...)):
    _rate_limit(request)
    if store.get_session_state(session_id) is None:
        raise HTTPException(404, "Session not found.")
    data = await _read_limited(audio, 10 * 1024 * 1024)
    if not data:
        raise HTTPException(400, "Empty audio file.")
    return await run_in_threadpool(_run_qa, session_id, audio_bytes=data)


@app.post("/text/ask")
def text_ask(request: AskTextRequest, http_request: Request):
    _rate_limit(http_request)
    return _run_qa(request.session_id, question=request.question)


@app.get("/evals/latest")
def evals_latest():
    report = store.latest_eval_report()
    if report is None:
        return {"available": False}
    return {"available": True, "report": report}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)
