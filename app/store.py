"""SQLite persistence via stdlib sqlite3. Money stored as TEXT (Decimal strings)."""
import json
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .config import BASE_DIR, get_db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY, created_at TEXT, status TEXT, explanation_json TEXT, claimed_at TEXT
);
CREATE TABLE IF NOT EXISTS documents(
    id TEXT PRIMARY KEY, session_id TEXT REFERENCES sessions(id), filename TEXT,
    doc_type TEXT, job_id TEXT, pages_processed INT, extract_cost_inr REAL,
    status TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS field_values(
    id INTEGER PRIMARY KEY, doc_id TEXT REFERENCES documents(id), field TEXT,
    value_json TEXT, confidence REAL, status TEXT, sources_json TEXT
);
CREATE TABLE IF NOT EXISTS findings(
    id INTEGER PRIMARY KEY, session_id TEXT REFERENCES sessions(id), rule_id TEXT,
    severity TEXT, title TEXT, detail TEXT, impact_inr TEXT, citations_json TEXT,
    lender_question TEXT
);
CREATE TABLE IF NOT EXISTS spans(
    id INTEGER PRIMARY KEY, session_id TEXT REFERENCES sessions(id), stage TEXT,
    duration_ms REAL, meta_json TEXT, created_at TEXT
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


_initialized_paths = set()
_init_lock = threading.Lock()


def _connect(db_path=None):
    path = Path(db_path) if db_path else get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    key = str(path.resolve())
    with _init_lock:
        if key not in _initialized_paths:
            conn.executescript(SCHEMA)
            cols = [r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()]
            if "claimed_at" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN claimed_at TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_session ON documents(session_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_fields_doc ON field_values(doc_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_spans_session ON spans(session_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_findings_session ON findings(session_id)")
            conn.commit()
            _initialized_paths.add(key)
    return conn


def claim_session(session_id, db_path=None):
    """Atomically claim a pending/failed session for a pipeline run."""
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE sessions SET status='running', claimed_at=? WHERE id=? AND status IN ('pending','failed')",
            (_now(), session_id),
        )
        conn.commit()
        return cur.rowcount == 1


def reset_stale_running(db_path=None, max_age_seconds=1800):
    """Reset long-stranded 'running' sessions to 'failed'.

    Fresh claims (another worker mid-pipeline) are left alone; only rows
    claimed longer ago than max_age_seconds — or legacy rows with no
    claimed_at — are reclaimed.
    """
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat()
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE sessions SET status='failed' WHERE status='running' "
            "AND (claimed_at IS NULL OR claimed_at < ?)",
            (cutoff,),
        )
        conn.commit()
        return cur.rowcount


def ping(db_path=None):
    try:
        with closing(_connect(db_path)) as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except Exception:
        return False


def delete_session(session_id, db_path=None):
    """Delete a session and all its rows. Returns True if it existed."""
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT id FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            return False
        conn.execute(
            "DELETE FROM spans WHERE session_id=?", (session_id,)
        )
        conn.execute(
            "DELETE FROM findings WHERE session_id=?", (session_id,)
        )
        conn.execute(
            "DELETE FROM field_values WHERE doc_id IN (SELECT id FROM documents WHERE session_id=?)",
            (session_id,),
        )
        conn.execute("DELETE FROM documents WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
        conn.commit()
        return True


def create_session(db_path=None):
    session_id = str(uuid.uuid4())
    with closing(_connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO sessions(id, created_at, status) VALUES (?, ?, 'pending')",
            (session_id, _now()),
        )
        conn.commit()
    return session_id


def update_session(session_id, status=None, explanation=None, db_path=None):
    sets, params = [], []
    if status is not None:
        sets.append("status = ?")
        params.append(status)
    if explanation is not None:
        sets.append("explanation_json = ?")
        params.append(json.dumps(explanation, default=str))
    if not sets:
        return
    params.append(session_id)
    with closing(_connect(db_path)) as conn:
        conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", params)
        conn.commit()


def get_session(session_id, db_path=None):
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def save_document(session_id, filename, db_path=None):
    doc_id = str(uuid.uuid4())
    with closing(_connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO documents(id, session_id, filename, doc_type, job_id, "
            "pages_processed, extract_cost_inr, status, created_at) "
            "VALUES (?, ?, ?, '', NULL, 0, 0, 'pending', ?)",
            (doc_id, session_id, filename, _now()),
        )
        conn.commit()
    return doc_id


def update_document(doc_id, db_path=None, **values):
    allowed = {"job_id", "doc_type", "pages_processed", "extract_cost_inr", "status"}
    sets = {k: v for k, v in values.items() if k in allowed}
    if not sets:
        return
    params = list(sets.values()) + [doc_id]
    with closing(_connect(db_path)) as conn:
        conn.execute(
            f"UPDATE documents SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ?",
            params,
        )
        conn.commit()


def save_fields(doc_id, field_values, db_path=None):
    rows = []
    for fv in field_values:
        sources = []
        for s in getattr(fv, "sources", []) or []:
            if isinstance(s, dict):
                sources.append(s)
            else:
                sources.append(
                    {"filename": s.filename, "page_num": s.page_num, "bbox_norm": s.bbox_norm}
                )
        rows.append(
            (
                doc_id,
                fv.field,
                json.dumps(fv.value, default=str),
                float(fv.confidence),
                fv.status,
                json.dumps(sources, default=str),
            )
        )
    with closing(_connect(db_path)) as conn:
        # Idempotent per document: a retry replaces prior rows, never duplicates.
        conn.execute("DELETE FROM field_values WHERE doc_id = ?", (doc_id,))
        conn.executemany(
            "INSERT INTO field_values(doc_id, field, value_json, confidence, status, sources_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()


def save_findings(session_id, findings, db_path=None):
    rows = []
    for f in findings:
        if isinstance(f, dict):
            rows.append(
                (
                    session_id, f.get("rule_id", ""), f.get("severity", ""), f.get("title", ""),
                    f.get("detail", ""),
                    str(f["impact_inr"]) if f.get("impact_inr") is not None else None,
                    json.dumps(f.get("citations", []), default=str), f.get("lender_question", ""),
                )
            )
        else:
            rows.append(
                (
                    session_id, f.rule_id, f.severity, f.title, f.detail,
                    str(f.impact_inr) if f.impact_inr is not None else None,
                    json.dumps(f.citations, default=str), f.lender_question,
                )
            )
    with closing(_connect(db_path)) as conn:
        conn.execute("DELETE FROM findings WHERE session_id = ?", (session_id,))
        conn.executemany(
            "INSERT INTO findings(session_id, rule_id, severity, title, detail, impact_inr, "
            "citations_json, lender_question) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()


def record_span(session_id, stage, duration_ms, meta=None, db_path=None):
    with closing(_connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO spans(session_id, stage, duration_ms, meta_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, stage, float(duration_ms), json.dumps(meta or {}, default=str), _now()),
        )
        conn.commit()


def list_documents(session_id, db_path=None):
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT * FROM documents WHERE session_id = ? ORDER BY rowid", (session_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def list_field_values(session_id, db_path=None):
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT fv.*, d.doc_type AS doc_doc_type FROM field_values fv "
            "JOIN documents d ON fv.doc_id = d.id "
            "WHERE d.session_id = ? ORDER BY fv.id",
            (session_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["doc_type"] = d.pop("doc_doc_type", "") or ""
        try:
            d["value"] = json.loads(d.pop("value_json"))
        except (TypeError, json.JSONDecodeError):
            d["value"] = None
        try:
            d["sources"] = json.loads(d.pop("sources_json") or "[]")
        except (TypeError, json.JSONDecodeError):
            d["sources"] = []
        out.append(d)
    return out


def list_findings(session_id, db_path=None):
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT * FROM findings WHERE session_id = ? ORDER BY id", (session_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["citations"] = json.loads(d.pop("citations_json") or "[]")
        except (TypeError, json.JSONDecodeError):
            d["citations"] = []
        out.append(d)
    return out


def list_spans(session_id, db_path=None):
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT * FROM spans WHERE session_id = ? ORDER BY id", (session_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            d["meta"] = {}
        out.append(d)
    return out


def latest_eval_report(db_path=None):
    path = BASE_DIR / "eval" / "report.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def get_session_state(session_id, db_path=None):
    session = get_session(session_id, db_path=db_path)
    if session is None:
        return None
    explanation = None
    if session.get("explanation_json"):
        try:
            explanation = json.loads(session["explanation_json"])
        except json.JSONDecodeError:
            explanation = None
    findings = list_findings(session_id, db_path=db_path)
    total = sum(
        (Decimal(str(f["impact_inr"])) for f in findings
         if f.get("severity") in ("high", "medium") and f.get("impact_inr") is not None),
        Decimal("0"),
    )
    questions, seen = [], set()
    for f in findings:
        q = (f.get("lender_question") or "").strip()
        if q and q not in seen:
            seen.add(q)
            questions.append(q)
    return {
        "id": session["id"],
        "status": session["status"],
        "created_at": session["created_at"],
        "documents": list_documents(session_id, db_path=db_path),
        "field_values": list_field_values(session_id, db_path=db_path),
        "findings": findings,
        "total_impact_inr": str(total),
        "lender_questions": questions,
        "explanation": explanation,
        "spans": list_spans(session_id, db_path=db_path),
    }
