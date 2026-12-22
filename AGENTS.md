# FinePrint Doctor — agent instructions

Read `BUILD_PLAN.md` for the full spec. The rules below are the non-obvious guardrails learned while building it.

## Environment

- Use `.venv/bin/python` (uv-managed Python 3.12) for every Python, pytest, uvicorn, and eval command. Never system `python3` (macOS 3.9.6 here).
- uv owns Python for this project; mise manages Node only — never add a Python version to mise for this project.
- Dependencies are frozen in `requirements.txt` (sarvamai pinned at 0.1.52). Fresh venv: `uv python install 3.12 && uv venv --python 3.12 && uv pip install --python .venv/bin/python -r requirements.txt`.
- Frontend is static vanilla JS with no build step and no CDN.

## Secrets

- `SARVAM_API_KEY` comes only from the environment / gitignored `.env`. Never hardcode, print, log, or commit it. `.env.example` holds a placeholder only.
- Never inspect `SarvamAI.__init__`'s signature — in sarvamai 0.1.52 it prints the configured key as the parameter default. Inspect method signatures and type fields only.

## Sarvam usage

- Before writing or changing Sarvam code, read https://docs.sarvam.ai/api/developer-tools/build-with-ai.md and follow its "Instructions for AI agents". Look up every endpoint, parameter, and model ID in the docs (append `.md` to page URLs) instead of relying on memory; if the installed SDK signature differs from docs/plan, inspect it locally and adapt — do not guess.
- Verified choices: Document AI Extract (one job per document, `schema` as a JSON string, basic mode; list price ₹1/page — verify before trusting spend); Chat V2 `client.chat.completions_v2` with `sarvam-105b` for narration and `sarvam-105b-conversations` for voice Q&A; Speech-to-Text `saaras:v4` with `mode="codemix"`; Text-to-Speech `bulbul:v4-flash`, `hi-IN`, speaker `aparna_hi_customer` (chunk text at ≤2,500 chars).
- Do **not** use `response_format={"type": "json_object"}` on `completions_v2` — verified live that it times out on sarvamai 0.1.52. Use explicit JSON prompting + strict parsing + citation-number validation (`app/prompts.py`), with the templated fallback.

## Project invariants

- All money math is deterministic `Decimal` code (`app/calculator.py`, `app/rules.py`). The LLM never computes or invents numbers; it only narrates verified findings.
- Every ₹/% figure shown to a user must trace to an extracted `FieldValue` (with citation) or a calculator output. Unvalidated LLM numbers must never reach the UI.
- Missing or low-confidence (< 0.70) critical fields produce `needs_check` findings — never a pass.
- No legal conclusions. Never say a charge is illegal/fraudulent or that the user should not sign; say what differs and suggest asking the lender to confirm in writing.
- Synthetic documents only, labelled as samples. Upload guardrails: ≤3 files, ≤10 pages/file, PDF/JPG/PNG, ≤25MB per file.
- Run the phase gate before moving on: offline ` .venv/bin/python -m pytest tests -q` must pass with zero API calls; live calls should be minimal and cached (`eval/` cache) where the plan allows.

## Common commands

```bash
.venv/bin/python main.py                                  # smoke test (1 chat call)
.venv/bin/python -m pytest tests -q                       # offline suite
.venv/bin/uvicorn app.main:app --reload --port 8000       # app at http://127.0.0.1:8000
.venv/bin/python eval/generate_docs.py                    # regenerate synthetic cases + samples/demo
.venv/bin/python eval/run_eval.py --limit 1               # partial live eval (cached)
.venv/bin/python eval/run_eval.py                         # full live eval (spends credits)
```
