# I built a Hinglish voice agent that checks your loan documents against each other

*Draft tutorial post (Discord / Sarvam Champions) — demo video: `docs/demo/fineprint-doctor-demo.mp4`*

Most borrowers don’t read their loan documents closely — and when they skim three of them (sanction letter, agreement, statement), the numbers often don’t match. My hackathon project, **FinePrint Doctor**, cross-checks the documents against each other, calculates what each mismatch costs in rupees, and lets you ask follow-up questions by voice in Hinglish.

## The core design decision: the LLM never does math

Sarvam Document AI Extract pulls named fields out of each document — with a confidence score and the page/box each value came from. Then plain Python takes over: eleven deterministic rules (interest mismatch, principal mismatch, hidden fees, EMI recomputation, deposit > 2× rent, escalation checks, unverifiable fields, balance-due flags…) compute every ₹ impact with `Decimal`. Only *after* that does an LLM explain the finished findings — and a validator rejects its output if any ₹/% figure doesn’t appear in the verified input, falling back to a templated explanation. The voice loop is the same pattern: Saaras (`saaras:v4`, codemix mode, with document keyterms) transcribes your question, `sarvam-105b-conversations` answers only from the findings context citing pages, and Bulbul (`bulbul:v4-flash`, `hi-IN`) speaks it back. The analysis step uses `sarvam-105b`.

```python
# One extract job per document — several files in one request merge results
job = client.doc_ai.extract(
    file=[("loan_agreement.pdf", f, "application/pdf")],
    schema=json.dumps(EXTRACT_SCHEMA),   # must be a JSON string, not a dict
    language="en-IN",
    mode="basic",  # ₹1/page list price; advanced is ₹2.50/page
)
# poll get_status(job_id=...) until terminal, then get_results(job_id=...)
# -> result, annotations (confidence + page/bbox sources), usage (pages)
```

## Eval, not vibes

I generated 24 synthetic cases (12 scenarios × 2 layouts; one scenario is a faded-scan edge case) with planted traps and ground truth, then ran the full pipeline live: **376/376 extracted fields correct, findings precision/recall/F1 = 1.00, ₹50 total extraction cost, extract p50 4.3s** (schema v1; the schema-v2 cached rerun is 16/16 loan cases perfect so far, with rent/messy cases pending credits). Results are cached per (file, schema) hash so re-runs don’t re-spend credits. Two honesty caveats: the cases are my own clean 1-page documents, and a real multi-month template receipt I tested afterwards exposed a schema gap (no period/received/balance fields) — now fixed with deterministic derivation (rent-for-period ÷ months) in schema v2.

## Hardest bug

My first live run “worked” — because the templated fallback silently covered a failure: `response_format={"type": "json_object"}` on `completions_v2` timed out on `sarvam-105b`. Only the persisted span (`source=template`) gave it away. I dropped `response_format` for explicit JSON prompting + parsing + validation, and made the fallback observable. Lesson: a fallback that hides failures will eventually hide the important one.

## Try it

```bash
uv python install 3.12 && uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
cp .env.example .env   # paste your SARVAM_API_KEY
.venv/bin/python main.py                     # 10-line smoke test
.venv/bin/uvicorn app.main:app --port 8000   # then "Load sample documents"
```

The demo: load samples, watch the interest mismatch (11.5% vs 14%) price out at ₹38,269.80 extra interest with both page citations, then ask *“Kya mujhe sign karna chahiye?”* — and hear a grounded answer that never pretends to be legal advice, only a list of questions to put to the lender in writing.
