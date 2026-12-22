"""LLM narration prompts + citation validator. The LLM narrates finished,
code-computed findings only; it never receives raw numbers to compute with,
and any output with figures not present in its input is rejected (template
fallback built directly from findings)."""
import json
import re
from decimal import Decimal, InvalidOperation

ANALYSIS_SYSTEM = (
    "You are given verified findings computed by code. Explain them in simple Hinglish "
    "(Devanagari script mixed with English money terms). Use ONLY the numbers and citations "
    "provided. Never calculate, never invent a number, never give legal advice — suggest "
    "questions to ask the lender. If a finding is missing, do not mention it. "
    "Never mention doc_id values, field names or JSON keys; refer to documents by name "
    "(for example sanction letter, loan agreement) and page numbers only. "
    'Reply with a single JSON object: {"headline": str, "explanation_hinglish": str, '
    '"lender_questions": [str]}. No markdown fences.'
)

VOICE_SYSTEM_RULES = (
    "Answer only from the provided context about this user's documents. Cite page numbers "
    "in speech, e.g. 'agreement ke page 3 par'. Reply in at most 3 short sentences of plain "
    "spoken Hindi (Devanagari). If the answer is not in the context, say so and suggest asking "
    "the lender. Always end money answers with the computed figure from the context. "
    "Never calculate a new number and never give legal advice."
)


def _finding_dict(finding):
    if isinstance(finding, dict):
        return finding
    return finding.to_dict()


def _compact_field(fv):
    if isinstance(fv, dict):
        sources = fv.get("sources") or []
        return {
            "doc_type": fv.get("doc_type", ""),
            "field": fv.get("field", ""),
            "value": fv.get("value"),
            "status": fv.get("status", ""),
            "confidence": fv.get("confidence"),
            "pages": [s.get("page_num") for s in sources if isinstance(s, dict)],
        }
    return {
        "doc_type": fv.doc_type,
        "field": fv.field,
        "value": fv.value,
        "status": fv.status,
        "confidence": fv.confidence,
        "pages": [s.page_num for s in fv.sources],
    }


def build_analysis_payload(findings_result, field_values):
    sanitized = []
    for finding in findings_result.findings:
        data = dict(_finding_dict(finding))
        data["citations"] = [
            {k: c.get(k) for k in ("filename", "page_num", "field")}
            if isinstance(c, dict) else c
            for c in data.get("citations", [])
        ]
        sanitized.append(data)
    return {
        "findings": sanitized,
        "total_impact_inr": str(findings_result.total_impact_inr),
        "lender_questions": list(findings_result.lender_questions),
        "field_values": [_compact_field(fv) for fv in field_values],
    }


def _norm_number(token):
    try:
        value = Decimal(str(token).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    return format(value.normalize(), "f")


def allowed_numbers(payload):
    text = json.dumps(payload, default=str)
    allowed = set()
    for token in re.findall(r"\d[\d,]*(?:\.\d+)?", text):
        normalized = _norm_number(token)
        if normalized is not None:
            allowed.add(normalized)
    return allowed


def _figures_in_text(text):
    figures = []
    patterns = [
        r"₹\s*(\d[\d,]*(?:\.\d+)?)",
        r"(\d[\d,]*(?:\.\d+)?)\s*(?:%|percent)",
        r"(?:Rs\.?|INR)\s*(\d[\d,]*(?:\.\d+)?)",
    ]
    for pattern in patterns:
        figures.extend(re.findall(pattern, text))
    return figures


def validate_numbers(text, allowed):
    """Every ₹/percent figure in text must appear in the input payload numbers."""
    for figure in _figures_in_text(text or ""):
        if _norm_number(figure) not in allowed:
            return False
    return True


def template_explanation(findings_result):
    findings = findings_result.findings
    questions = list(findings_result.lender_questions)
    total = findings_result.total_impact_inr
    if not findings:
        headline = "Documents mein koi mismatch nahi mila"
        explanation = (
            "Extracted values mein koi mismatch nahi mila. Phir bhi sign karne se pehle "
            "saare pages khud dhyaan se padhein."
        )
    else:
        noun = "cheez" if len(findings) == 1 else "cheezein"
        headline = f"Sign karne se pehle {len(findings)} {noun} check karein"
        lines = []
        for f in findings[:5]:
            lines.append(_finding_dict(f)["detail"])
        if total and total > 0:
            lines.append(
                f"Anumaanit kul asar: ₹{total:,.2f} (extracted values par aadharit)."
            )
        explanation = "Dhyaan dein: " + " ".join(lines)
    return {
        "headline": headline,
        "explanation_hinglish": explanation,
        "lender_questions": questions,
    }


def _parse_analysis(text):
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("analysis is not an object")
    headline = data.get("headline")
    explanation = data.get("explanation_hinglish")
    questions = data.get("lender_questions")
    if not isinstance(headline, str) or not headline.strip():
        raise ValueError("headline missing")
    if not isinstance(explanation, str) or not explanation.strip():
        raise ValueError("explanation missing")
    if not isinstance(questions, list) or not all(isinstance(q, str) for q in questions):
        raise ValueError("lender_questions invalid")
    return {
        "headline": headline.strip(),
        "explanation_hinglish": explanation.strip(),
        "lender_questions": [q.strip() for q in questions if q.strip()],
    }


def analyze_findings(findings_result, field_values, chat_fn):
    """Returns (explanation_dict, source) where source is 'llm' or 'template'."""
    payload = build_analysis_payload(findings_result, field_values)
    messages = [
        {"role": "system", "content": ANALYSIS_SYSTEM},
        {"role": "user", "content": "Verified findings JSON:\n" + json.dumps(payload, default=str)},
    ]
    try:
        # No response_format: verified live against sarvamai 0.1.52 that
        # json_object mode on completions_v2/read timeout, while the plain
        # prompt-based JSON reply parses and validates. Prompt + parser +
        # number validator + template fallback are the safety net.
        raw = chat_fn(messages, model="sarvam-105b")
        parsed = _parse_analysis(raw)
        if not validate_numbers(json.dumps(parsed, ensure_ascii=False), allowed_numbers(payload)):
            return template_explanation(findings_result), "template"
        return parsed, "llm"
    except Exception:
        return template_explanation(findings_result), "template"


def build_voice_messages(context, question):
    system = (
        VOICE_SYSTEM_RULES
        + "\nContext (verified findings and extracted fields):\n"
        + json.dumps(context, default=str)[:12000]
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": question},
    ]
