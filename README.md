# FinePrint Doctor

> A Hinglish voice agent that cross-checks your rent/loan documents against each other, calculates the hidden-charge impact, and tells you exactly what to challenge before signing.

**Demo:** [guided walkthrough video (65s)](docs/demo/fineprint-doctor-demo.mp4) · assembled from live UI captures; offline macOS hi-IN voice narrates in Hinglish, and the voice segment replays the product's own Bulbul answer audio

![FinePrint Doctor demo walkthrough](docs/demo/demo.gif)

Upload up to 3 documents (sanction letter, loan agreement, bank statement — or rent agreement + receipts). The agent extracts every money-relevant field **with page citations and confidence**, deterministic code cross-checks the documents and calculates the ₹ impact of every mismatch with `Decimal` (never LLM arithmetic), an LLM only *narrates* the verified findings in plain Hinglish, and you can ask follow-up questions **by voice** and hear spoken answers grounded only in that cited data. No legal advice — output is always “flag / ask the lender to confirm in writing.”

## Architecture

```
Browser (static vanilla JS, MediaRecorder)
  |  upload / sample-docs          |  voice or text question
  v                                v
FastAPI (app/main.py) ──spans──> metrics (p50/p95, cost) ──> SQLite (store.py)
  |
  ├─ per document (parallel threads):
  |    Sarvam Document AI Extract (1 job/doc, schema JSON string)
  |      -> normalize (FieldValue: value + confidence + page/bbox citations)
  ├─ rules R1–R11 (pure, Decimal calculator) -> findings + ₹ impacts
  ├─ narration: sarvam-105b over verified findings only
  |    -> citation/number validator -> else templated explanation
  └─ voice Q&A: Saaras:v4 codemix STT -> sarvam-105b-conversations
       -> Bulbul:v4-flash hi-IN TTS -> spoken answer
```

Docs: `BUILD_PLAN.md` is the full spec (phases, rule table R1–R11 (R11 added after v1), schemas). `main.py` at the repo root is the original one-call smoke test and still works.

## Quickstart

Prereqs: [`uv`](https://docs.astral.sh/uv/) (`brew install uv` on this Mac). The project venv is uv-managed Python 3.12 — never system `python3` (3.9 here). mise manages Node on this machine only; it must not be given a Python version for this project.

```bash
cd sarvam
uv python install 3.12
uv venv --python 3.12
source .venv/bin/activate            # or call .venv/bin/* directly
uv pip install -r requirements.txt   # frozen for Python 3.12 (sarvamai==0.1.52)

cp .env.example .env                 # paste your SARVAM_API_KEY after =
                                     # .env is gitignored — never commit/print it

.venv/bin/python main.py             # smoke test: one chat completion
.venv/bin/python eval/generate_docs.py   # regenerate eval cases + samples/demo (safe to rerun)
.venv/bin/uvicorn app.main:app --reload --port 8000
# open http://127.0.0.1:8000  ->  "Load sample documents" -> "Check my documents"
```

Offline tests (zero API credits): `.venv/bin/python -m pytest tests -q` — **53 passed**.

Live eval (spends credits; Extract results are cached under `eval/cache/`):

```bash
.venv/bin/python eval/generate_docs.py        # cases/ is gitignored: always generate first
.venv/bin/python eval/run_eval.py --limit 1   # one case, cached for re-runs
.venv/bin/python eval/run_eval.py --out report-v3.json  # full run: 26 cases (24 synthetic + 2 messy; needs API credits). Use --out to preserve the committed schema-v1 report.json
.venv/bin/python eval/run_eval.py --cached-only --out report-v2-partial.json  # needs the author's uncommitted eval/cache/; on a fresh clone every case cache-misses, so a live run is required
```

## SDK notes (verified against sarvamai 0.1.52 + docs.sarvam.ai)

No guessed parameters: signatures were inspected locally and cross-checked with the Welcome/quickstart/endpoint docs.

- Client: `SarvamAI(api_subscription_key=os.environ["SARVAM_API_KEY"])` (loaded from `.env` by `app/config.py`; placeholder in `.env.example`). **Never inspect `SarvamAI.__init__`'s signature** — in 0.1.52 it prints the configured key as the parameter default. Inspect method signatures / type fields only.
- Document AI Extract: `client.doc_ai.extract(file=[(filename, fileobj, mime)], schema=json.dumps(schema), language="en-IN", mode="basic")` — **one job per document** (several files in one request merge into one result). Poll `get_status(job_id=…)` to a terminal state, then `get_results(job_id=…)` → `result`, `annotations` (`confidence` + `sources[{page_num, filename, bbox_norm}]`; the live API also returns `document_id`/`region_norm` — normalization ignores extra keys), `usage.pages_processed`. Basic mode list price ₹1/page (pay-as-you-go, Dec 2026 docs) — encoded as a config constant, verify before trusting spend.
- Chat: `client.chat.completions_v2(model="sarvam-105b", messages=[…])` for analysis narration; `sarvam-105b-conversations` for voice Q&A. Reply: `response.choices[0].message.content`.
- Speech-to-text: `client.speech_to_text.transcribe(file=…, model="saaras:v4", mode="codemix", keyterms=[…])` → `response.transcript` (REST, ≤30s).
- Text-to-speech: `client.text_to_speech.convert(text=…, language_code="hi-IN", model="bulbul:v4-flash", speaker="aparna_hi_customer")` → `response.audios` (base64 WAV; ≥2,500 chars must be chunked — `app/sarvam_client.py` chunks and concatenates WAV frames). `aparna_hi_customer` is a valid speaker literal in the installed SDK.

Models used, and why: Document AI Extract (schema'd fields + citations/confidence per document), `sarvam-105b` (reasoning model to narrate verified findings), `sarvam-105b-conversations` (dialogue-tuned, low latency for voice), `saaras:v4` codemix (Hinglish questions), `bulbul:v4-flash` hi-IN (spoken Hindi answers).

## Metrics (measured — see Status for schema-version notes)

| Measurement | Value |
|---|---|
| Offline test suite | 53 passed (`pytest tests -q`) |
| Demo pipeline (3 sample PDFs, extracted in parallel; measured in-session at demo time — spans live in the local `outputs/` DB, not committed) | `completed` in 9.7s total; ~8.0–8.1s per 1-page doc; cost ₹3.00 (3 pages × ₹1 basic) |
| Demo findings | R1 interest mismatch (11.5% vs 14%) — extra interest **₹38,269.80**, citations sanction p.1 + agreement p.1; no other findings |
| Voice round-trip (live, same session) | STT 0.71s → LLM 0.51s → TTS 2.65s; transcript was the Hinglish question, answer cited both pages and the ₹38,269.80 figure |
| Eval (full: 24/24 cases, schema v1) | Extraction 376/376 fields; findings precision/recall/F1 = 1.00 (TP 28, FP 0, FN 0 across R1–R10); extract latency p50 4.3s / p95 8.0s (sequential runner, n=50); cost ₹50 total (= ₹3 partial run + ₹47 new pages in the full run, at ₹1/page basic list) |
| Multi-month receipt check (user-provided sample, schema v2) | Extracted period 6 months + rent-for-period ₹180,000 → derived monthly rent ₹30,000 (deterministic division in code, confidence 0.79); amount received ₹100,000 / balance due ₹100,000 → single R11 info finding, no R10 |
| Messy-document probes (synthetic, not in the 24-case eval) | 3-page loan agreement: every ground-truth field exact with correct per-page citations (p.1/p.2/p.3), 11.3s for 3 pages. Rotated + blurred + JPEG photo-style receipt: every field exact, derived monthly rent ₹18,000 (₹54,000 ÷ 3), single R11 finding |
| Cached demo mode | `POST /sessions/sample?mode=cached` rebuilds the demo session from committed `samples/demo/extract_cached.json` with a visible badge and canned voice Q&A — zero API calls, survives credit exhaustion |
| Browser voice format (WebM/Opus) | A WebM/Opus recording (the format `MediaRecorder` produces) converts and transcribes exactly through `POST /voice/ask` (HTTP 200, grounded Hindi answer, no error stage) |
| Document AI latency observed overall | ~8–47s per page depending on run/load (async job; poll, don't block; measured in-session, spans in local `outputs/` DB) |

## 90-second demo script

1. **Load sample documents** → **Check my documents** (live extraction, needs API credits). **Zero-credit path:** press **Load cached demo** instead — findings appear instantly from committed precomputed extraction, with a visible “Cached demo data” badge. In cached mode the voice step works only by sending/mic-recording an audio clip (returns the canned answer); the text chips intentionally return an honest cached-demo notice with no audio.
2. Point at the findings table: “Interest: sanction letter says 11.5% (p.1), agreement says 14% (p.1) → extra ₹38,269.80 over tenure.” Note the citations and the templated/LLM Hinglish explanation — every figure traces to a finding.
3. Ask by voice (or tap the chip): *“Kya mujhe sign karna chahiye?”* — play the spoken answer citing both pages. (It will never say “don’t sign” — it will say what to ask the lender.)
4. Show the **Questions to ask the lender** checklist and the metrics strip (real measured spans + cost).

## Hardest bug

**`response_format={"type":"json_object"}` silently broke LLM narration live.** The first full pipeline run produced a correct template explanation, so the demo *looked* fine — only the persisted `llm_analysis` span (`source=template`) revealed the LLM path had failed. Direct debugging showed the `json_object` mode on `chat.completions_v2` (SDK 0.1.52, `sarvam-105b`) **reads-time-out**, while the same call without `response_format` returns parseable JSON that passes the number validator. Fix: drop `response_format`, rely on the explicit JSON prompt + strict parser + citation-number validator + tested template fallback. Lesson encoded in code and tests: a fallback that hides failures must still be observable (span `source` field), or you ship a demo you think is using the LLM when it isn’t. (Second live catch during the same fix: the LLM echoed internal `doc_id` UUIDs into user-facing text — payload citations sent to the LLM are now sanitized to filename/page/field, and the system prompt forbids internal identifiers.)

## Limitations

- The full 24-case eval (376/376 fields, P/R/F1 1.00) was run under schema v1. Schema v2 (multi-month receipt fields, below) was added afterwards and verified by unit tests, a live user-provided receipt, — the full suite has **not** been rerun under v2 (the schema change invalidates the eval cache; a rerun would cost another ~₹50). A rent_clean spot-check under v2 (zero findings, as expected) was verified live separately.
- The demo video is a guided walkthrough assembled from live UI captures with Sarvam-TTS narration (`docs/make_demo_video.py`), not a raw screencast; the browser microphone path itself was verified at the API level with a WebM/Opus recording rather than captured on camera.
- Voice is REST-only (≤30s questions, chunked answers); WebSocket streaming is a stretch goal.
- Upload guardrails (≤3 files, ≤10 pages/file, ≤25MB, PDF/JPG/PNG) are enforced in-app; the PDF page count is an approximation (object-header count), adequate for this demo’s PDFs.
- Demo-grade hardening only: no auth (session IDs act as capabilities), a simple in-memory per-IP rate limit on expensive POSTs, and uploaded documents are retained locally under `outputs/{session_id}/` so citation chips can reopen them — delete `outputs/` to purge. Add real auth, signed URLs and retention/deletion before any public deployment.
- Rent escalation (R8) uses fractional years (`days/365.25`); rent receipts carry no dedicated period-date field in the fixed extract schema, so the receipt’s start date is used when present.
- Synthetic documents only. No auth, multi-tenancy, billing, or production deployment — local demo.

## Status

- Phases 0–6 implemented and gated: env/SDK verification, offline core (calculator/normalize/rules/findings/store, 20 tests), live Document AI pipeline, synthetic eval set (12 scenarios × 2 variants = 24 cases, 50 PDFs + ground truth), LLM narration with citation validator + template fallback, full UI, voice pipeline (mocked tests + one live round-trip).
- Phase 7: eval runner implemented with caching; **full 24-case live run completed under schema v1** (metrics above; `eval/report.json`). Schema v2 afterwards added `rent_period_months`, `rent_for_period_inr`, `amount_received_inr`, `balance_due_inr`, deterministic monthly derivation in normalization, and an R11 balance-due info rule — verified live on a real multi-month receipt sample plus unit tests (53 passed) and a **schema-v2 cached rerun: 16/16 cases perfect (264/264 fields, P/R/F1 1.00; `eval/report-v2-partial.json`)** — the remaining 8 cases + 2 messy probes are uncached and pending API credits (the key hit HTTP 402 mid-rerun; see Limitations) .
- Phase 8: this README, `docs/PORTFOLIO.md` (one-pager), `docs/TUTORIAL.md` (draft post), and the guided demo video (`docs/demo/fineprint-doctor-demo.mp4` + `demo.gif`, generator in `docs/make_demo_video.py`). The GitHub repo is public and pushed; `.env`, `.venv/`, `outputs/`, `eval/cache/` and `eval/cases/` remain gitignored and uncommitted.
