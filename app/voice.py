"""Voice Q&A helpers: context building + grounded answering.

Stage orchestration (spans, partial-failure handling) lives in main.py's
_run_qa; these helpers are independently unit-testable with a fake client.
"""
from . import prompts, sarvam_client as sarvam
from .config import VOICE_MODEL


def build_context(state):
    doc_types = {d.get("id"): d.get("doc_type", "") for d in state.get("documents", [])}
    fields = []
    for fv in state.get("field_values", []):
        fields.append(
            {
                "doc_type": fv.get("doc_type") or doc_types.get(fv.get("doc_id"), ""),
                "field": fv.get("field", ""),
                "value": fv.get("value"),
                "status": fv.get("status", ""),
                "confidence": fv.get("confidence"),
                "pages": [s.get("page_num") for s in (fv.get("sources") or []) if isinstance(s, dict)],
                "filename": (fv.get("sources") or [{}])[0].get("filename", "") if fv.get("sources") else "",
            }
        )
    return {
        "findings": state.get("findings", []),
        "total_impact_inr": state.get("total_impact_inr"),
        "lender_questions": state.get("lender_questions", []),
        "field_values": fields,
    }


def keyterms_from_state(state):
    terms = []
    for fv in state.get("field_values", []):
        if fv.get("field") == "lender_name" and isinstance(fv.get("value"), str):
            terms.append(fv["value"])
    terms += ["EMI", "sanction letter", "processing fee", "interest rate", "loan agreement"]
    seen, out = set(), []
    for term in terms:
        key = term.lower()
        if key not in seen and term.strip():
            seen.add(key)
            out.append(term.strip())
    return out[:50]


def transcribe_audio(audio_bytes, state):
    return sarvam.transcribe(audio_bytes, keyterms=keyterms_from_state(state))


def answer_question(state, question):
    messages = prompts.build_voice_messages(build_context(state), question)
    return sarvam.chat(messages, model=VOICE_MODEL, max_tokens=400).strip()


def speak_text(text):
    return sarvam.speak(text)
