import json
from decimal import Decimal

from app.findings import FindingsResult
from app.prompts import analyze_findings, template_explanation, validate_numbers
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
