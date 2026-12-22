# FinePrint Doctor — Full Technical Build Plan (Agent Handoff)

> **How to use this file:** Give this whole file to the coding agent with the instruction:
> "Read BUILD_PLAN.md in full. Implement it phase by phase (Phase 0 → 8). After each phase, run the tests/smoke checks listed for that phase before moving on. Do not skip phases. Never commit `.env` or any API key. If a Sarvam SDK method signature differs from what is written here, inspect the installed SDK (`python -c "import inspect; from sarvamai import SarvamAI; print(inspect.signature(...))"`) and the docs at https://docs.sarvam.ai, then adapt — do not guess."

---

## 1. Product definition

**One-line idea (hackathon form):**
> Building a Hinglish voice agent that cross-checks your rent/loan documents against each other, calculates the hidden-charge impact, and tells you exactly what to challenge before signing.

**Name:** FinePrint Doctor
**Track:** Save More Money (Sarvam Year-End Hackathon, Dec 25–30)
**User:** An Indian borrower/tenant who received 2–3 paper/PDF documents (sanction letter, loan agreement, bank statement — or rent agreement + rent receipts) and cannot reliably compare them.

**Core promise:** Upload up to 3 documents → agent extracts every money-relevant field **with page citations and confidence** → deterministic code cross-checks the documents against each other and calculates the ₹ impact of every mismatch/hidden charge → LLM explains findings in plain Hinglish → user asks follow-up questions **by voice** and hears spoken answers grounded only in extracted, cited data.

**Explicit non-goals (do not build):**
- No loan/rent document summarizer as the main feature (prior-art cliché; Sarvam's own Document AI already extracts)
- No LLM arithmetic — all money math is deterministic Python (`decimal.Decimal`)
- No legal advice. Output language is always "flag / ask the lender," never "this is illegal"
- No real lender/bank calls in MVP. Output includes a ready-to-send question list instead
- No document types beyond: `sanction_letter`, `loan_agreement`, `bank_statement`, `rent_agreement`, `rent_receipt`
- No auth, multi-tenancy, billing, or production deployment (local demo only)

**Demo script (the 90-second story the UI must support):**
1. Click "Load sample documents" (synthetic set, see §9)
2. Agent extracts 3 docs, shows findings table: e.g. "Interest: sanction letter says 11.5% (p.1), agreement says 14% (p.3) → extra ₹48,210 over tenure"
3. Judge asks by voice in Hinglish: *"Kya mujhe sign karna chahiye?"* → spoken answer citing both pages
4. Findings panel shows "Questions to ask the lender" checklist

---

## 2. Sarvam APIs — verified shapes (use these exactly)

Auth: every call uses header/key `api_subscription_key=os.environ["SARVAM_API_KEY"]` via `SarvamAI(...)`. Existing smoke test in `main.py` already does this; keep its `.env` loading pattern.

### 2.1 Document AI Extract (per document — one job per file)
Critical: **submit one job per document.** Several files in one request merge into one result and you lose per-document values, which breaks cross-document checks.

```python
import json, time
from sarvamai import SarvamAI

client = SarvamAI(api_subscription_key=os.environ["SARVAM_API_KEY"])

with open(path, "rb") as f:
    job = client.doc_ai.extract(
        file=[("loan_agreement.pdf", f, "application/pdf")],  # list of (filename, fileobj, mime)
        schema=json.dumps(schema),   # MUST be a JSON string, not a dict (dict raises AttributeError)
        language="en-IN",            # document's main language; "hi-IN" for Hindi docs
    )

TERMINAL = {"completed", "partially_completed", "failed", "rejected"}
while True:
    st = client.doc_ai.get_status(job_id=job.job_id)
    if st.status in TERMINAL:
        break
    time.sleep(3)  # poll every 3–5s; give up after 180s per doc

res = client.doc_ai.get_results(job_id=job.job_id)
res.result        # dict: field -> value (null if not found in document)
res.annotations   # mirrors result shape: field -> {"confidence": 0..1, "sources": [{"page_num":..,"filename":..,"bbox_norm":[x1,y1,x2,y2]}]}
res.usage         # {"pages_total":..,"pages_processed":..,"pages_succeeded":..,"pages_failed":..}
```

Rules:
- `null` value + `confidence: 0` + no sources = field absent. **Never treat absent as zero, never invent a value.**
- `mode="basic"` default; `mode="advanced"` only if basic misses cross-page values (slower, costlier) — make it a config flag, default basic.
- Output format default JSON. Ignore CSV/XLSX download endpoints.
- Docs: https://docs.sarvam.ai/doc-ai/extract/overview , response format: https://docs.sarvam.ai/doc-ai/extract/response-format

### 2.2 Chat (LLM)
Existing pattern in `main.py`:
```python
response = client.chat.completions_v2(
    model="sarvam-105b",                 # reasoning/analysis model — verify exact string in installed SDK/docs
    messages=[{"role": "system", "content": "..."}, {"role": "user", "content": "..."}],
)
text = response.choices[0].message.content
```
- Use `sarvam-105b` for the analysis/explanation step (structured reasoning over findings).
- Use `sarvam-105b-conversations` (already proven in `main.py`) for the voice Q&A step (dialogue-tuned, low latency).
- The LLM **never** receives raw extracted numbers to compute with. It receives finished findings (rule output, already-calculated ₹ values, citations) and only narrates/answers from them.

### 2.3 Speech-to-text (voice questions)
```python
resp = client.speech_to_text.transcribe(
    file=open("question.wav", "rb"),
    model="saaras:v4",
    mode="codemix",            # Hinglish code-mixed speech; alternatives: transcribe/translate/verbatim/translit
    keyterms=["EMI", "sanction letter", "processing fee"],  # up to 50; pass document terms
)
transcript = resp.transcript
```
REST file transcription for MVP (≤30s clips). WebSocket streaming (`speech_to_text_streaming`) is a stretch goal only after REST works end-to-end.

### 2.4 Text-to-speech (spoken answers)
```python
from sarvamai.play import save
audio = client.text_to_speech.convert(
    text="...",
    language_code="hi-IN",
    model="bulbul:v4-flash",
    speaker="aparna_hi_customer",   # verify a valid hi-IN speaker in installed SDK/docs voices list; omit/replace if invalid
)
save(audio, "answer.wav")  # decodes base64 wav for you; or decode manually to serve bytes to the browser
```
Notes: ≤2,500 chars per REST request — chunk long answers at sentence boundaries. Hinglish spoken answers should be short plain Hindi (Devanagari) sentences; write ₹ amounts as digits (Bulbul handles reading them) — verify with one test call.

### 2.5 Pricing/limits to encode in metrics (verify on pricing page before hardcoding)
Document AI (from product page): Parse ₹0.50/page, Extract ₹1/page. Cost/doc = `res.usage.pages_processed × EXTRACT_INR_PER_PAGE` (config constant, default 1.0, comment "verify at https://www.sarvam.ai/api-pricing").
Demo guardrails: max 3 files/session, max 10 pages/file, max file size well under API limits. Reject with a clear UI error beyond that.

---

## 3. Tech stack (fixed — do not substitute without stating why)

| Layer | Choice | Why |
|---|---|---|
| Backend | Python 3.11+, FastAPI, uvicorn | Sarvam SDK is Python; matches team's FastAPI/asyncio hiring bar |
| Sarvam access | `sarvamai` SDK (`pip install sarvamai`, pin version after Phase 0 check) | Official SDK; Document AI + chat + STT + TTS in one client |
| DB | SQLite via stdlib `sqlite3` (no ORM) | Zero-setup local demo; schema in §6 |
| Frontend | Single static HTML page + vanilla JS served by FastAPI (`/static`) | No build step; demo reliability over framework points |
| PDF generation (synthetic eval docs) | `reportlab` (`pip install reportlab`) | Deterministic PDFs with planted traps |
| Tests | `pytest` | Rules/calculator/eval are pure Python — must be testable offline with zero API credits |
| Env | `.env` (already present, gitignored) + `.env.example` with placeholder keys only | Secrets never in repo |

Concurrency model: FastAPI async endpoints; Document AI polling done in a background task/thread per document (polling is blocking HTTP — run via `asyncio.to_thread` or a small thread pool, never block the event loop). Simple in-process job dict is enough; SQLite persists results for the eval/metrics page.

---

## 4. Repository layout (target)

```
sarvam/
  BUILD_PLAN.md            # this file
  .env                     # existing — never commit, never print
  .env.example             # SARVAM_API_KEY=xxxx  (placeholder only)
  .gitignore               # existing — ensure .env, __pycache__, outputs/ ignored
  requirements.txt
  README.md                # filled in Phase 8 (architecture, metrics, demo instructions)
  app/
    __init__.py
    main.py                # FastAPI app: endpoints in §7, serves static UI
    config.py              # env loading (reuse main.py pattern), constants: LOW_CONFIDENCE=0.70, prices, timeouts
    sarvam_client.py       # lazy singleton SarvamAI client; wrappers: extract_document(), chat(), transcribe(), speak()
    schemas.py             # EXTRACT_SCHEMA (dict, §5.2) + Pydantic models for API in/out
    normalize.py           # Extract result+annotations -> list[FieldValue]
    rules.py               # deterministic cross-document checks R1–R10 (§5.4) — pure functions, no I/O
    calculator.py          # Decimal money math: emi(), total_interest(), extra_cost_of_rate() — pure functions
    findings.py            # Finding assembly: severity ranking, ₹ impact aggregation, lender-question generation (templated, not LLM)
    prompts.py             # analysis prompt + voice-Q&A system prompt (§5.5), citation validator
    voice.py               # /voice/ask pipeline: STT -> conversations LLM -> TTS, latency spans
    store.py               # sqlite3: sessions, documents, field_values, findings, metrics_spans
    metrics.py             # latency span recording (perf_counter), p50/p95 calc, cost rollup
  static/
    index.html             # single-page UI (§8)
    app.js
    style.css
  eval/
    generate_docs.py       # synthetic scenario PDFs + ground_truth.json (§9)
    run_eval.py            # runs pipeline over eval set, writes report.json + updates metrics tables
    scenarios.json         # planted-trap definitions (source of truth for generator + expected findings)
    report.json            # generated — latest eval results (precision/recall, latency, cost)
  samples/                 # generated PDFs land here (gitignore outputs, commit 1 demo set)
  tests/
    test_calculator.py     # EMI/interest fixtures with hand-computed expected values
    test_rules.py          # normalized-field fixtures -> expected findings, incl. missing/low-confidence cases
    test_normalize.py      # fake Extract payloads -> FieldValue mapping, null handling
    test_voice_mock.py     # voice pipeline with Sarvam client mocked (no credits)
  outputs/                 # generated audio/exports (gitignored)
  main.py                  # existing smoke test — keep working; do not delete until Phase 8 README references it
```

---

## 5. Core logic spec

### 5.1 Document classification
Extract schema includes `document_type` with description: *"One of: sanction_letter, loan_agreement, bank_statement, rent_agreement, rent_receipt, unknown. Choose the single best match."* Rules only fire on recognised type pairs. `unknown` docs are extracted but produce only a "couldn't classify — manual check" finding, never silent pass.

### 5.2 Extract schema (single unified schema sent for every document)

Send the JSON-stringified version of exactly this shape (descriptions are load-bearing — they guide extraction):

```python
EXTRACT_SCHEMA = {
  "type": "object",
  "properties": {
    "document_type":        {"type": "string", "description": "One of: sanction_letter, loan_agreement, bank_statement, rent_agreement, rent_receipt, unknown"},
    "lender_name":          {"type": "string", "description": "Bank/NBFC/landlord name, exactly as printed"},
    "borrower_name":        {"type": "string", "description": "Applicant/borrower/tenant name"},
    "principal_amount_inr": {"type": "number", "description": "Loan principal sanctioned, in INR, number only"},
    "interest_rate_percent_per_annum": {"type": "number", "description": "Annual interest rate as a percent number, e.g. 11.5 means 11.5%"},
    "processing_fee_inr":   {"type": "number", "description": "One-time processing fee in INR"},
    "prepayment_penalty_percent": {"type": "number", "description": "Prepayment/foreclosure penalty as percent number, if stated"},
    "late_fee_inr":         {"type": "number", "description": "Late payment fee in INR, if stated"},
    "tenure_months":        {"type": "number", "description": "Loan tenure in months"},
    "emi_inr":              {"type": "number", "description": "Stated monthly EMI in INR"},
    "monthly_rent_inr":     {"type": "number", "description": "Monthly rent in INR (rent documents)"},
    "security_deposit_inr": {"type": "number", "description": "Security deposit in INR (rent documents)"},
    "escalation_percent_per_annum": {"type": "number", "description": "Annual rent escalation percent (rent documents)"},
    "lock_in_months":       {"type": "number", "description": "Lock-in period in months, if stated"},
    "notice_period_days":   {"type": "number", "description": "Notice period in days, if stated"},
    "agreement_start_date": {"type": "string", "description": "Start date as YYYY-MM-DD"},
    "total_charges_inr":    {"type": "number", "description": "Sum of all charges/fees listed in a statement, in INR"},
  }
}
```

### 5.3 Normalization (`normalize.py`)
For each document, zip `result` + `annotations` into:

```python
@dataclass
class Source: filename: str; page_num: int; bbox_norm: list[float] | None
@dataclass
class FieldValue:
    doc_id: str; doc_type: str; field: str
    value: Any | None            # None if absent
    confidence: float            # 0.0 if absent
    sources: list[Source]
    status: str                  # "ok" | "missing" | "low_confidence"  (low if confidence < LOW_CONFIDENCE=0.70)
```
Pure function, fully unit-tested with fixture payloads, including: null fields, missing annotations key, multiple sources, partially_completed jobs.

### 5.4 Deterministic rules (`rules.py`) — the heart of the product
Each rule: pure function over `list[FieldValue]` → `list[Finding]`. A `Finding` = `{rule_id, severity: "high"|"medium"|"info"|"needs_check", title, detail, impact_inr: Decimal|None, citations: [{doc_id, field, page_num, filename}], lender_question: str}`.

Missing (`None`) or low-confidence inputs must NEVER produce a "match/pass" — they produce `needs_check` findings ("couldn't verify X — page quality low / field absent").

| ID | Check | Fires when | Impact calc |
|---|---|---|---|
| R1 | Interest-rate mismatch | sanction_letter vs loan_agreement rates differ by > 0.05 pp | `extra_cost_of_rate()` (§5.6) |
| R2 | Principal mismatch | principal differs between the two loan docs by > ₹1 | difference amount |
| R3 | Hidden fee | a fee (processing/late/prepayment) appears in agreement or statement but is absent from sanction letter | fee amount |
| R4 | EMI mismatch | stated EMI vs recomputed EMI from (principal, rate, tenure) differs by > max(1% of stated, ₹500) | monthly diff × tenure |
| R5 | Tenure mismatch | tenure differs between loan docs | None (info) |
| R6 | Rent mismatch | monthly_rent differs: agreement vs receipt/statement | monthly diff |
| R7 | Deposit flag | security_deposit > 2 × monthly_rent | deposit amount (info severity; wording "ask why", never legality claims) |
| R8 | Escalation check | latest rent receipt ≠ agreement rent grown by escalation% over elapsed years (tolerance 1%) | monthly diff |
| R9 | Hidden term | prepayment penalty or late fee present in agreement, absent in sanction letter | fee × expected frequency (state assumption in detail text) |
| R10 | Unverifiable critical field | any of {interest_rate, principal, emi, monthly_rent} is missing/low-confidence in a doc where it's expected | None — severity `needs_check` |

Severity ranking for UI: sort by `impact_inr` desc, then severity. Aggregate `total_impact_inr` = sum of high/medium impacts (state in UI: "estimated, based on extracted values").

### 5.5 LLM steps (`prompts.py`) — narration only, never computation
1. **Analysis narration** (`sarvam-105b`): input = findings JSON (already computed) + field table. Output (parsed JSON, validated): `{headline: str, explanation_hinglish: str, lender_questions: list[str]}`.
   - System prompt must state: "You are given verified findings computed by code. Explain them in simple Hinglish (Devanagari script mixed with English money terms). Use ONLY the numbers and citations provided. Never calculate, never invent a number, never give legal advice — suggest questions to ask. If a finding is missing, do not mention it."
   - **Citation validator:** every ₹/% figure in the LLM output must appear in the findings input; if validation fails, fall back to a templated explanation built directly from findings (template path must exist and be tested). Never ship unvalidated LLM numbers to the UI.
2. **Voice Q&A** (`sarvam-105b-conversations`): system prompt includes the findings context (compact JSON, ≤ ~3k tokens) + rules: answer only from context; cite page numbers in speech ("agreement ke page 3 par…"); ≤3 short sentences; plain spoken Hindi; if the answer isn't in context say so and suggest asking the lender; always end money answers with the computed figure from context.

### 5.6 Calculator (`calculator.py`, `Decimal`, ROUND_HALF_UP, 2dp)
```python
def emi(principal, annual_rate_percent, tenure_months) -> Decimal:
    r = Decimal(str(annual_rate_percent)) / Decimal(1200)
    if r == 0: return principal / tenure_months
    f = (1 + r) ** tenure_months
    return principal * r * f / (f - 1)

def total_interest(principal, annual_rate_percent, tenure_months) -> Decimal:
    return emi(...) * tenure_months - principal

def extra_cost_of_rate(principal, rate_a, rate_b, tenure_months) -> Decimal:
    return total_interest(principal, rate_b, tenure_months) - total_interest(principal, rate_a, tenure_months)
```
Hand-computed fixtures in tests (e.g. ₹500,000 @ 11.5% × 60mo; ₹500,000 @ 14% × 60mo → assert exact extra interest).

### 5.7 Voice pipeline (`voice.py`)
`POST /voice/ask` (multipart audio file ≤30s):
1. `transcribe(mode="codemix", model="saaras:v4", keyterms=[doc terms: lender name, "EMI", field names])` → transcript (log latency span `stt`)
2. Conversations LLM with findings context → answer text (span `llm`)
3. TTS `bulbul:v4-flash`, `language_code="hi-IN"` (span `tts`) → wav bytes
4. Return `{transcript, answer_text, audio_wav_base64, spans_ms}`; UI plays audio, shows transcript+text
Fallback: if any stage fails, return partial JSON with `error_stage` and typed-text fallback still works (text question box always present in UI).

---

## 6. Data model (SQLite, `store.py`)

```sql
sessions(id TEXT PK, created_at TEXT, status TEXT)                       -- status: running|done|failed
documents(id TEXT PK, session_id TEXT FK, filename TEXT, doc_type TEXT,
          job_id TEXT, pages_processed INT, extract_cost_inr REAL, created_at TEXT)
field_values(id INTEGER PK, doc_id TEXT FK, field TEXT, value_json TEXT,
             confidence REAL, status TEXT, sources_json TEXT)
findings(id INTEGER PK, session_id TEXT FK, rule_id TEXT, severity TEXT,
         title TEXT, detail TEXT, impact_inr TEXT, citations_json TEXT, lender_question TEXT)
spans(id INTEGER PK, session_id TEXT FK, stage TEXT, duration_ms REAL, meta_json TEXT, created_at TEXT)
```
Money stored as TEXT (Decimal string) to avoid float drift. `store.py` exposes: `create_session()`, `save_document()`, `save_fields()`, `save_findings()`, `record_span()`, `latest_eval_report()`.

---

## 7. Backend endpoints (`app/main.py`)

| Method & path | Purpose | Notes |
|---|---|---|
| `GET /` | Serve UI | `FileResponse(static/index.html)` |
| `POST /sessions` | Create session, accept 1–3 file uploads (multipart `files[]`) | Validate count/size/pages; store temp files under `outputs/{session_id}/` |
| `GET /sessions/{id}` | Session state: docs, fields, findings, explanation, spans | Polled by UI while running |
| `POST /sessions/{id}/run` | Start pipeline (background task): extract per doc → normalize → rules → calculator → LLM narration | Idempotent per session; guard double-run |
| `POST /voice/ask` | Multipart audio + `session_id` → transcript/answer/audio (§5.7) | Text fallback: `POST /text/ask` JSON `{session_id, question}` same LLM+TTS path |
| `GET /evals/latest` | Latest `eval/report.json` contents | Powers metrics panel |
| `GET /health` | `{ok, sarvam_key_present: bool, sdk_version}` | Never leak the key itself |

Pipeline orchestration (`run`): for each doc → `extract_document()` (submit, poll ≤180s, fetch results, record span `extract:{filename}` + cost from `usage.pages_processed`) → normalize → persist → after all docs: rules → calculator impacts → findings persist → LLM narration (validate citations, else template) → status `done`. Any doc job `failed`/`rejected` → session continues with remaining docs + a `needs_check` finding naming the failed file. Timeout per doc is a finding, not a crash.

---

## 8. Frontend (`static/` — vanilla JS, no framework)

Single page, three stacked panels:
1. **Documents panel:** 3 labeled drop zones (Sanction letter / Loan agreement / Statement-or-receipt) + "Load sample documents" button (loads generated PDFs from `samples/` via the same upload path) + big "Check my documents" button + progress per document (submitted → extracting → done, from `/sessions/{id}` polling every 2s).
2. **Findings panel:** ranked findings table — severity badge, title, ₹ impact (formatted Indian numbering, e.g. ₹48,210), citations rendered as `agreement.pdf p.3` chips (click → no-op tooltip with bbox is fine; no PDF viewer needed), expandable detail, aggregate "estimated total impact" header, "Questions to ask" checklist (from findings + validated LLM list).
3. **Voice panel:** push-to-talk button (MediaRecorder; record ≤30s; progress state) + text input fallback + transcript bubble + answer text + audio playback. Pre-scripted demo question chips: *"Kya mujhe sign karna chahiye?"*, *"Sabse zyada paisa kahan phans raha hai?"*
4. **Metrics strip (footer):** p50/p95 per stage (extract/llm/stt/tts), cost per document set, latest eval precision/recall — read from span data + `/evals/latest`. This strip is a judging differentiator; keep it honest (real measured values only).

Style: clean, readable, mobile-tolerable. No external CDN dependencies (offline demo safety). All dynamic text via `textContent` (no innerHTML with user/LLM content — XSS hygiene).

---

## 9. Eval harness (`eval/`)

**Scenario generator (`generate_docs.py` + `scenarios.json`):** 12 scenarios × 2 variants = 24 cases. Each scenario defines: doc set (types + field values to print), planted traps (which rules must fire, with expected ₹ impact), and ground-truth field values. PDFs rendered with reportlab: realistic headers, tables for charges, signature blocks. Include edge cases: one blurry/low-contrast PNG case (expect low-confidence/`needs_check`, never a crash), one case with a field simply absent (expect R10), one clean case with **zero** traps (expect zero high findings — false-positive guard).

`ground_truth.json` per case: `{case_id, docs: [{filename, type, fields: {...}}], expected_findings: [{rule_id, impact_inr}]}`.

**Runner (`run_eval.py`):** for each case → full pipeline (real Document AI calls; respect rate limits, sequential) → compare:
- Field extraction accuracy per field (exact match, numeric tolerance ₹1 / 0.05pp)
- Finding precision/recall/F1 per rule and overall (impact compared within 2% tolerance)
- Latency p50/p95 per stage; cost per case from `pages_processed`
Writes `eval/report.json` + prints a table. Must be re-runnable; cache Extract results per (file hash, schema hash) under `eval/cache/` so re-runs don't re-spend credits — cache key documented in report.

**Offline tests (no credits):** `tests/test_calculator.py`, `test_rules.py`, `test_normalize.py` run against fixture JSON in `tests/fixtures/`. These gate every phase.

---

## 10. Metrics & observability (`metrics.py`)
- `record_span(session_id, stage, duration_ms, meta)` around every external call: `extract_poll:{filename}`, `llm_analysis`, `stt`, `llm_qa`, `tts`, `pipeline_total`.
- Structured log line per span (JSON to stdout): `{ts, session_id, stage, ms, status, error?}`.
- `/health` + footer metrics read from persisted spans. Report p50/p95, never averages alone.
- **One hard bug, documented:** README must contain a "Hardest bug" section — real incident from the build (e.g. merged multi-file Extract results, dict-vs-JSON-string schema error, EMI float drift) with root cause + fix. Judges ask about this; inventing a fake one is detectable in code review.

---

## 11. Build phases & acceptance gates (agent: do in order)

**Phase 0 — Verify & scaffold.** Check installed `sarvamai` version; inspect signatures of `doc_ai.extract/get_status/get_results`, `chat.completions_v2`, `speech_to_text.transcribe`, `text_to_speech.convert`; record findings in README "SDK notes". Run existing `main.py` smoke test. Create layout from §4, `requirements.txt`, `.env.example`. **Gate:** smoke test passes; signatures noted; no guessed params remain.

**Phase 1 — Offline core.** `calculator.py`, `normalize.py`, `rules.py`, `findings.py`, `store.py` + full unit tests with fixtures. **Gate:** `pytest` green, zero API calls needed.

**Phase 2 — Document AI integration.** `sarvam_client.extract_document()` + `/sessions` create/run skeleton (no LLM yet; explanation = template text from findings). **Gate:** 3 sample PDFs (handmade simple ones) extract live; field table + findings render in a minimal page; spans recorded.

**Phase 3 — Synthetic eval set.** `generate_docs.py`, `scenarios.json`, 24 cases + ground truth. **Gate:** generator runs, PDFs open correctly, ground truth matches printed values by construction.

**Phase 4 — LLM narration.** Analysis prompt + citation validator + template fallback (§5.5). **Gate:** validator rejects a deliberately corrupted output in test; UI shows explanation; no uncited numbers anywhere (grep-able: every ₹ figure in UI traces to a finding).

**Phase 5 — Full UI.** All panels in §8 incl. metrics strip and sample-docs button. **Gate:** full demo script (§1) completable by mouse only, recorded audio of question optional.

**Phase 6 — Voice.** `/voice/ask` + `/text/ask`, MediaRecorder UI, demo question chips. Verify one real `saaras:v4` codemix + one `bulbul:v4-flash` hi-IN call early in this phase (speaker validity check). **Gate:** spoken Hinglish question → transcript → grounded spoken answer ≤ a few seconds end-to-end; spans prove it.

**Phase 7 — Eval run & hardening.** `run_eval.py` live run, cache, report; error paths (failed job, timeout, oversized file, bad audio); fallback demo mode: bundled cached Extract JSON for the sample set so the demo survives API outage (toggle clearly labeled "cached demo data" if used live). **Gate:** `eval/report.json` exists with real numbers; killing network mid-demo still completes via cache path.

**Phase 8 — Ship artifacts.** README (architecture diagram ASCII or mermaid, how-to-run, metrics table from real eval, cost/doc, "hardest bug", limitations, Sarvam models used and why each), 60–90s demo video script + recording (live + fallback), one-page portfolio summary (problem, demo gif frames, metrics, target team: Applied AI Agents / Chanakya backend), tutorial-style build post draft for Discord/Champions. **Gate:** fresh-clone-style run works from README alone; `git status` shows no `.env`, no outputs, no cache dirs committed.

---

## 12. Constraints & safety (agent: treat as hard rules)

1. Secrets only from `.env`/environment. Never hardcode, log, or print `SARVAM_API_KEY`. `.env.example` contains placeholders only.
2. **Synthetic documents only** in repo/samples/eval. No real loan/rent papers, no real names/accounts. Sample PDFs are generated fictions — label them inside the PDF footer ("SAMPLE — generated for hackathon demo").
3. Every number shown to the user must trace to an extracted `FieldValue` (with citation) or a deterministic calculator output. LLM output is validated against findings before display.
4. Low confidence (<0.70) or missing critical fields → `needs_check` UI state, never green "all good."
5. No legal conclusions. Approved phrasing patterns: "X differs between documents — ask the lender to confirm in writing." Banned: "illegal", "fraud", "you should not sign."
6. Upload guardrails: ≤3 files/session, ≤10 pages/file, PDF/JPG/PNG only, per-file size cap with clear error. Temp files under `outputs/{session_id}/`, cleaned on session completion (keep extracted JSON + spans).
7. All external calls wrapped with timeouts + typed errors; pipeline degrades per-document, never whole-session crash.
8. Keep `main.py` smoke test passing until Phase 8; it is the known-good reference for client construction.

---

## 13. Schedule (hackathon Dec 25–30; plan to finish Dec 29, buffer Dec 30)

| Day | Phases | End-of-day artifact |
|---|---|---|
| (pre) Dec 22–24 | Phase 0 + start Phase 1 | SDK verified, offline core tests green |
| Dec 25 | Phase 1 finish, Phase 2 | Live extraction on sample PDFs |
| Dec 26 | Phase 3, Phase 4 | Eval set generated; cited explanations |
| Dec 27 | Phase 5, Phase 6 start | UI complete; voice test call proven |
| Dec 28 | Phase 6 finish, Phase 7 | Voice demo + first eval report |
| Dec 29 | Phase 7 hardening, Phase 8 | Demo video recorded, README metrics final |
| Dec 30 | Buffer / submission only | No new features |

Daily visibility (part of the plan, not optional): post progress + one metric/bug per day in Discord `#community-buildathons`; final day publish the tutorial-style post and apply for Sarvam Champions (Creator track) with the build as evidence.

---

## 14. Definition of done (submission checklist)

- [ ] Demo script (§1) runs live end-to-end: upload/sample → findings with citations → ₹ impacts → voice Q&A
- [ ] `pytest` green offline; eval report exists with real precision/recall, p50/p95 latency, cost/doc
- [ ] README: architecture, run instructions, SDK notes, metrics table, hardest-bug section, limitations
- [ ] Demo video (live recording + cached fallback) ≤90s
- [ ] No secrets, no real documents, no generated outputs in repo; `.env.example` present
- [ ] Form one-liner matches what was built (see §1)
- [ ] One-page portfolio + Champions Creator application drafted from the build

**Target teams this evidences:** Applied AI Engineer (Sarvam Agents) — flows, tools, evals, observability; SDE-2 Chanakya — document ingestion pipelines, FastAPI backend; Deployment Strategist — working BFSI prototype. Explicitly not targeted: ML Engineer, Vision (requires PyTorch training/fine-tuning evidence this build does not produce).
