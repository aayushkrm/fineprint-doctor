"""FinePrint Doctor API. Endpoints per BUILD_PLAN §7."""
import base64
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config, findings as findings_module, metrics, normalize, prompts, sarvam_client, store, voice
from .findings import FindingsResult
from .rules import Finding
from .schemas import AskTextRequest

config.load_env()

app = FastAPI(title="FinePrint Doctor")
STATIC_DIR = config.BASE_DIR / "static"
DEMO_DIR = config.BASE_DIR / "samples" / "demo"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _sdk_version():
    try:
        from importlib.metadata import version

        return version("sarvamai")
    except Exception:
        return "unknown"


@app.get("/health")
def health():
    config.load_env()
    return {"ok": True, "sarvam_key_present": config.sarvam_key_present(), "sdk_version": _sdk_version()}


def _count_pdf_pages(data):
    matches = re.findall(rb"/Type\s*/Page(?![s])", data)
    if matches:
        return len(matches)
    counts = [int(x) for x in re.findall(rb"/Count\s+(\d+)", data)]
    return max(counts) if counts else 1


def _page_count(filename, data):
    if Path(filename).suffix.lower() == ".pdf":
        return _count_pdf_pages(data)
    return 1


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
async def create_session(files: list[UploadFile] = File(...)):
    items = [((f.filename or "document.pdf"), await f.read()) for f in files]
    return _create_session_from_items(items)


@app.post("/sessions/sample")
def create_sample_session():
    pdfs = sorted(DEMO_DIR.glob("*.pdf"))[: config.MAX_FILES]
    if not pdfs:
        raise HTTPException(404, "Sample documents not found. Run eval/generate_docs.py first.")
    # Files already live under samples/demo/; the pipeline resolves them there.
    session_id = store.create_session()
    doc_ids = [store.save_document(session_id, p.name) for p in pdfs]
    return {"session_id": session_id, "document_ids": doc_ids, "status": "pending"}


def _state_or_404(session_id):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    state["metrics"] = metrics.stage_summary(state.get("spans", []))
    state["cost_total_inr"] = round(
        sum(float(d.get("extract_cost_inr") or 0) for d in state.get("documents", [])), 2
    )
    return state


@app.get("/sessions/{session_id}")
def get_session(session_id: str):
    return _state_or_404(session_id)


@app.get("/sessions/{session_id}/documents/{doc_id}/file")
def document_file(session_id: str, doc_id: str):
    """Serve an uploaded/sample document so citation chips can open its source page."""
    if store.get_session(session_id) is None:
        raise HTTPException(404, "Session not found.")
    doc = next((d for d in store.list_documents(session_id) if d["id"] == doc_id), None)
    if doc is None:
        raise HTTPException(404, "Document not found in this session.")
    path = _doc_path(session_id, doc["filename"]).resolve()
    allowed_roots = [(config.get_outputs_dir() / session_id).resolve(), DEMO_DIR.resolve()]
    if not path.exists() or not any(path.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(404, "Document file not found.")
    media_types = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
    return FileResponse(path, media_type=media_types.get(path.suffix.lower(), "application/octet-stream"))


def _doc_path(session_id, filename):
    uploaded = config.get_outputs_dir() / session_id / filename
    if uploaded.exists():
        return uploaded
    demo = DEMO_DIR / filename
    if demo.exists():
        return demo
    return uploaded


def _extract_one(session_id, doc_row):
    doc_id, filename = doc_row["id"], doc_row["filename"]
    try:
        with metrics.timed_span(session_id, f"extract:{filename}") as meta:
            outcome = sarvam_client.extract_document(_doc_path(session_id, filename))
            meta.update({"job_id": outcome.job_id, "status": outcome.status, "pages": outcome.pages_processed})
        cost = round(outcome.pages_processed * config.EXTRACT_INR_PER_PAGE, 2)
        doc_type = outcome.result.get("document_type") or ""
        completed = outcome.status in ("completed", "partially_completed")
        store.update_document(
            doc_id, job_id=outcome.job_id, doc_type=doc_type if isinstance(doc_type, str) else "",
            pages_processed=outcome.pages_processed, extract_cost_inr=cost,
            status="done" if completed else "failed",
        )
        if not completed:
            return doc_id, [], f"Extraction did not complete for {filename} (status: {outcome.status})."
        fields = normalize.normalize_result(doc_id, outcome.result, outcome.annotations, filename=filename)
        store.save_fields(doc_id, fields)
        return doc_id, fields, None
    except Exception as exc:
        try:
            store.update_document(doc_id, status="failed")
        except Exception:
            pass
        return doc_id, [], f"Extraction failed for {filename}: {type(exc).__name__}: {exc}"


def run_pipeline(session_id):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    if state["status"] in ("running", "done"):
        return state
    store.update_session(session_id, status="running")
    try:
        with metrics.timed_span(session_id, "pipeline_total"):
            docs = store.list_documents(session_id)
            all_fields, failures = [], []
            if docs:
                with ThreadPoolExecutor(max_workers=min(3, len(docs))) as pool:
                    futures = {pool.submit(_extract_one, session_id, d): d for d in docs}
                    for future in as_completed(futures):
                        _doc_id, fields, error = future.result()
                        all_fields.extend(fields)
                        if error:
                            failures.append(error)

            result = findings_module.assemble(all_fields)
            finding_objs = list(result.findings)
            for error in failures:
                filename = error.split("for ", 1)[-1].split(":")[0].split(" (")[0] if "for " in error else ""
                finding_objs.append(
                    Finding(
                        "EXTRACT", "needs_check", "A document could not be read", error, None,
                        [{"doc_id": "", "field": "", "page_num": None, "filename": filename}],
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
            metrics.record_span(session_id, "llm_analysis", (time.perf_counter() - start) * 1000, {"source": source})
            store.update_session(session_id, status="done", explanation=explanation)
        return store.get_session_state(session_id)
    except Exception:
        try:
            store.update_session(session_id, status="failed")
        except Exception:
            pass
        raise


@app.post("/sessions/{session_id}/run")
def run_session(session_id: str, background_tasks: BackgroundTasks):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    if state["status"] == "running":
        return {"session_id": session_id, "status": "running"}
    if state["status"] == "done":
        return {"session_id": session_id, "status": "done"}
    background_tasks.add_task(run_pipeline, session_id)
    return {"session_id": session_id, "status": "running"}


def _latest_spans_ms(session_id):
    wanted = {}
    for span in reversed(store.list_spans(session_id)):
        stage = span.get("stage", "")
        key = "extract" if stage.startswith("extract") else stage
        if key not in wanted:
            wanted[key] = round(float(span.get("duration_ms") or 0), 1)
    return wanted


def _run_qa(session_id, question=None, audio_bytes=None):
    state = store.get_session_state(session_id)
    if state is None:
        raise HTTPException(404, "Session not found.")
    transcript = question or ""
    answer, audio_b64, error_stage = "", None, None

    if audio_bytes is not None:
        try:
            with metrics.timed_span(session_id, "stt") as meta:
                transcript = voice.transcribe_audio(audio_bytes, state)
                meta["chars"] = len(transcript)
        except Exception:
            error_stage = "stt"

    if error_stage is None:
        try:
            with metrics.timed_span(session_id, "llm_qa"):
                answer = voice.answer_question(state, transcript)
        except Exception:
            error_stage = "llm"

    if error_stage is None:
        try:
            with metrics.timed_span(session_id, "tts"):
                wav = voice.speak_text(answer)
                audio_b64 = base64.b64encode(wav).decode()
        except Exception:
            error_stage = "tts"

    result = {
        "transcript": transcript,
        "answer_text": answer,
        "audio_wav_base64": audio_b64,
        "spans_ms": _latest_spans_ms(session_id),
    }
    if error_stage:
        result["error_stage"] = error_stage
    return result


@app.post("/voice/ask")
async def voice_ask(session_id: str = Form(...), audio: UploadFile = File(...)):
    if store.get_session_state(session_id) is None:
        raise HTTPException(404, "Session not found.")
    data = await audio.read()
    if not data:
        raise HTTPException(400, "Empty audio file.")
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "Audio file too large.")
    return _run_qa(session_id, audio_bytes=data)


@app.post("/text/ask")
def text_ask(request: AskTextRequest):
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
