import json
from decimal import Decimal

from app.findings import FindingsResult
from app.prompts import (
    analysis_allowed_sets,
    analyze_findings,
    build_analysis_payload,
    template_explanation,
    validate_figures,
    validate_numbers,
)
from app.rules import Finding


def make_result():
    finding = Finding(
        "R1", "high", "Interest rate differs between documents",
        "Sanction letter says 11.5%, loan agreement says 14%. Extra interest ₹38,269.80.",
        Decimal("38269.80"),
        [{"doc_id": "a1", "field": "interest_rate_percent_per_annum", "page_num": 3, "filename": "loan_agreement.pdf"}],
        "Please confirm in writing whether the rate is 11.5% or 14%.",
    )
    return FindingsResult([finding], Decimal("38269.80"), [finding.lender_question])


def test_validate_numbers():
    allowed = {"500000", "11.5", "14"}
    assert validate_numbers("Rate is 11.5% on ₹500,000", allowed)
    assert not validate_numbers("Rate is 99% on ₹1,00,000", allowed)


def test_analyze_accepts_grounded_llm_output():
    def fake_chat(messages, model=None, **kwargs):
        assert model == "sarvam-105b"
        return json.dumps({
            "headline": "Rate check karein",
            "explanation_hinglish": "Agreement mein 14% hai, jabki sanction letter mein 11.5%. Asar ₹38,269.80 hai.",
            "lender_questions": ["Please confirm in writing whether the rate is 11.5% or 14%."],
        })

    explanation, source = analyze_findings(make_result(), [], fake_chat)
    assert source == "llm"
    assert explanation["headline"] == "Rate check karein"


def test_analyze_rejects_uncited_numbers_falls_back_to_template():
    def fake_chat(messages, model=None, **kwargs):
        return json.dumps({
            "headline": "Bad numbers",
            "explanation_hinglish": "Aapko ₹99,999.99 extra dena hoga.",
            "lender_questions": [],
        })

    explanation, source = analyze_findings(make_result(), [], fake_chat)
    assert source == "template"
    dumped = json.dumps(explanation, ensure_ascii=False)
    assert "99,999" not in dumped
    assert "38,269.80" in dumped  # template built from verified finding


def test_analyze_fallback_on_garbage_and_exception():
    def garbage(messages, model=None, **kwargs):
        return "not json at all"

    def boom(messages, model=None, **kwargs):
        raise RuntimeError("api down")

    for fake in (garbage, boom):
        explanation, source = analyze_findings(make_result(), [], fake)
        assert source == "template"
        assert explanation["lender_questions"]


def test_template_clean_case():
    explanation = template_explanation(FindingsResult([], Decimal("0"), []))
    assert "mismatch nahi mila" in explanation["headline"]
    assert explanation["lender_questions"] == []


def test_classified_validator_rejects_tenure_as_money_and_invented_figures():
    payload = build_analysis_payload(make_result(), [])
    money, percent = analysis_allowed_sets(payload)
    assert "38269.8" in money
    assert "11.5" in percent and "14" in percent
    # A tenure value (60) must not pass as a money figure.
    assert not validate_figures("Extra charges ₹60 lagenge", money, percent)
    # Invented figures in words / bare-rupee forms are rejected.
    assert not validate_figures("Aapko 99999 rupees extra dena hoga", money, percent)
    assert not validate_figures("Total asar 12 percent hai", money, percent)
    # Grounded figures pass.
    assert validate_figures("Asar ₹38,269.80 hai, rate 14% hai", money, percent)
    # Bare large numbers and word-number magnitudes cannot smuggle figures.
    assert not validate_figures("extra 99999 hoga", money, percent)
    assert not validate_figures("nabbey hazaar rupaye lagenge", money, percent)
    assert not validate_figures("ninety thousand rupees", money, percent)
    # Hindi percent word is classified like %.
    assert validate_figures("rate 14 pratishat hai", money, percent)
    assert not validate_figures("rate 99 pratishat hai", money, percent)


def test_voice_answer_validates_numbers_and_falls_back(monkeypatch):
    from app import voice

    state = {
        "documents": [],
        "field_values": [],
        "findings": [{
            "rule_id": "R1", "severity": "high", "title": "Rate differs",
            "detail": "Sanction 11.5%, agreement 14%, extra ₹38,269.80.",
            "impact_inr": "38269.80", "citations": [], "lender_question": "Confirm?",
        }],
        "total_impact_inr": "38269.80",
        "lender_questions": ["Confirm?"],
    }
    monkeypatch.setattr(
        voice.sarvam, "chat",
        lambda messages, model=None, **kw: "Aapko 99999 rupees extra dena hoga.",
    )
    answer = voice.answer_question(state, "kitna extra hai?")
    assert "99999" not in answer
    assert "38,269.80" in answer  # template fallback built from the verified finding
