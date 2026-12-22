# FinePrint Doctor — portfolio summary

**One-liner:** A Hinglish voice agent that cross-checks your rent/loan documents against each other, calculates the hidden-charge impact, and tells you exactly what to challenge before signing.

**Demo:** [Guided walkthrough video (65s, Hinglish narration)](demo/fineprint-doctor-demo.mp4) — assembled from live captures of the running app; narration is an offline hi_IN voice reading Hinglish, and the voice segment replays the product's own Bulbul answer audio. Script: README “90-second demo script”.

![FinePrint Doctor demo walkthrough](demo/demo.gif)

## Problem

Indian borrowers and tenants sign bundles of paper/PDF documents — sanction letter vs loan agreement, rent agreement vs receipts — that quietly contradict each other on interest rates, principals, EMIs, fees and deposits. Comparing them by eye is error-prone, and generic “document summarizer + chatbot” products don’t calculate anything.

## What I built

Upload up to 3 documents → per-document Sarvam Document AI extraction with confidence and page citations → deterministic `Decimal` cross-checks (rules R1–R11) that calculate the ₹ impact of every mismatch → an LLM that *only narrates* those verified findings in Hinglish behind a citation-number validator (with a tested templated fallback) → voice follow-ups (Saaras codemix → conversations LLM → Bulbul TTS) grounded only in the extracted data, ending with a ready-to-send “Questions to ask the lender” checklist. Every external call is timed/costed into spans shown in the UI.

Stack: Python 3.12, FastAPI, official `sarvamai` SDK, SQLite (stdlib), single static page (vanilla JS, MediaRecorder), pytest. No auth/billing/production deployment — local hackathon demo, synthetic documents only, no legal advice (output is always “ask the lender to confirm in writing”).

## Sarvam models used and why

| API | Model | Role |
|---|---|---|
| Document AI Extract | Sarvam Vision, basic mode | Schema fields + confidence + page/bbox citations, one job per document |
| Chat V2 | `sarvam-105b` | Narration of code-computed findings only (never arithmetic) |
| Chat V2 | `sarvam-105b-conversations` | Low-latency grounded voice Q&A |
| Speech-to-Text | `saaras:v4`, `codemix` | Hinglish questions with document keyterms |
| Text-to-Speech | `bulbul:v4-flash`, `hi-IN` | Spoken Hindi answers |

## Measured results (real runs, not targets)

- Demo session: 3 documents extracted in parallel, pipeline 9.7s, ₹3 extraction cost; interest mismatch (11.5% vs 14%) quantified at **₹38,269.80** extra interest with both page citations.
- Voice round-trip: STT 0.7s → LLM 0.5s → TTS 2.6s; the browser’s WebM/Opus recording format was also verified end-to-end through `/voice/ask`.
- Eval harness (24 synthetic cases × 2 layouts, schema v1): **376/376 fields exact; findings precision/recall/F1 = 1.00** (TP 28, FP 0, FN 0; schema v1 — schema-v2 cached rerun 16/16 loan cases perfect, rent/R11 cases pending credits); extract p50 4.3s / p95 8.0s; ₹50 total at ₹1/page list.
- Robustness probes after the eval: a 3-page agreement extracted every field with correct per-page citations; a rotated/blurred photo-style multi-month receipt derived monthly rent ₹18,000 and a balance-due finding. Multi-month receipts (rent-for-period ÷ months, received/balance) are supported deterministically in schema v2.
- Offline suite: 53 tests passing with zero API credits (calculator fixtures with hand-computed EMI values, rules, normalization, validator rejection, mocked voice).

## Hardest bug

`response_format={"type": "json_object"}` on `completions_v2` timed out live on `sarvam-105b`, and the templated fallback made the demo *look* fine — only the persisted span (`source=template`) exposed it. Fix: prompt-based JSON + strict parser + number validator + observable fallback. Full story in README.

## Evidence for target teams

- **Applied AI Agents:** agent flow with deterministic tools beside the LLM, citation validation, eval harness with caching and precision/recall, span-based observability (p50/p95 + cost per call).
- **Chanakya-style backend:** document-ingestion pipeline (upload guardrails → async per-document jobs → normalization → rules → persistence), typed failures per document instead of whole-session crashes.
- Explicitly not claimed: ML model training/fine-tuning (none was needed or done).

Code: https://github.com/aayushkrm/fineprint-doctor — run instructions, SDK notes, demo script and limitations in the README.
