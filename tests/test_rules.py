from collections import Counter
from decimal import Decimal

from app import calculator, findings
from app.normalize import FieldValue, Source
from app.rules import evaluate


def fv(doc_id, doc_type, field, value, conf=0.95, page=1):
    if value is None:
        return FieldValue(doc_id, doc_type, field, None, 0.0, [], "missing")
    status = "low_confidence" if conf < 0.70 else "ok"
    return FieldValue(
        doc_id, doc_type, field, value, conf,
        [Source(f"{doc_type}.pdf", page, [0.0, 0.0, 1.0, 1.0])], status,
    )


def doc(doc_id, doc_type, values, page=1, conf=0.95):
    return [fv(doc_id, doc_type, k, v, conf=conf, page=page) for k, v in values.items()]


def loan_pair(s_rate=11.5, a_rate=11.5, s_principal=500000, a_principal=500000,
              s_tenure=60, a_tenure=60, s_extra=None, a_extra=None, s_emi="correct", a_emi="correct"):
    s_emi_val = float(calculator.emi(s_principal, s_rate, s_tenure)) if s_emi == "correct" else s_emi
    a_emi_val = float(calculator.emi(a_principal, a_rate, a_tenure)) if a_emi == "correct" else a_emi
    sanction = {
        "document_type": "sanction_letter", "principal_amount_inr": s_principal,
        "interest_rate_percent_per_annum": s_rate, "tenure_months": s_tenure,
        "emi_inr": s_emi_val, "processing_fee_inr": 5000,
        "late_fee_inr": None, "prepayment_penalty_percent": None,
    }
    agreement = {
        "document_type": "loan_agreement", "principal_amount_inr": a_principal,
        "interest_rate_percent_per_annum": a_rate, "tenure_months": a_tenure,
        "emi_inr": a_emi_val, "processing_fee_inr": 5000,
        "late_fee_inr": None, "prepayment_penalty_percent": None,
    }
    sanction.update(s_extra or {})
    agreement.update(a_extra or {})
    return (
        doc("s1", "sanction_letter", sanction, page=1)
        + doc("a1", "loan_agreement", agreement, page=3)
    )


def rule_ids(fields):
    return [f.rule_id for f in evaluate(fields)]


def by_rule(fields, rule_id):
    return [f for f in evaluate(fields) if f.rule_id == rule_id]


def test_r1_interest_mismatch_with_exact_impact_and_citations():
    fields = loan_pair(s_rate=11.5, a_rate=14)
    assert rule_ids(fields) == ["R1"]
    finding = by_rule(fields, "R1")[0]
    assert finding.severity == "high"
    assert finding.impact_inr == Decimal("38269.80")
    assert {c["page_num"] for c in finding.citations} == {1, 3}


def test_clean_loan_has_no_findings():
    assert evaluate(loan_pair()) == []


def test_r2_principal_mismatch():
    fields = loan_pair(a_principal=550000)
    assert rule_ids(fields) == ["R2"]
    assert by_rule(fields, "R2")[0].impact_inr == Decimal("50000")


def test_r4_emi_mismatch():
    correct = calculator.emi(500000, "11.5", 60)
    fields = loan_pair(a_emi=float(correct + 3000))
    assert rule_ids(fields) == ["R4"]
    assert by_rule(fields, "R4")[0].impact_inr == Decimal("180000.00")


def test_r3_and_r9_hidden_fees_and_terms():
    fields = loan_pair(
        s_extra={"processing_fee_inr": None},
        a_extra={"processing_fee_inr": 7500, "late_fee_inr": 500, "prepayment_penalty_percent": 2},
    )
    counts = Counter(rule_ids(fields))
    # Deduped: R3 reports the processing fee; R9 reports late/prepayment terms.
    assert counts["R3"] == 1
    assert counts["R9"] == 2  # late + prepayment terms
    for finding in evaluate(fields):
        assert finding.severity in ("high", "medium")
    # Single impact owner per fee: processing counted by R3, late fee by R9.
    assembled = findings.assemble(fields)
    assert assembled.total_impact_inr == Decimal("8000")
    r3_impacts = [f.impact_inr for f in assembled.findings if f.rule_id == "R3"]
    assert r3_impacts == [Decimal("7500.00")] or r3_impacts == [Decimal("7500")]


def test_r1_r4_no_double_count_when_rate_gap_priced():
    # Agreement states 14% but its EMI was computed at the sanctioned 11.5%.
    fields = loan_pair(s_rate=11.5, a_rate=14, a_emi=10996.30)
    found = evaluate(fields)
    assert {f.rule_id for f in found} == {"R1", "R4"}
    r1 = [f for f in found if f.rule_id == "R1"][0]
    r4 = [f for f in found if f.rule_id == "R4"][0]
    assert r1.impact_inr == Decimal("38269.80")
    assert r4.impact_inr is None  # same interest, already counted in R1
    assert findings.assemble(fields).total_impact_inr == Decimal("38269.80")


def test_r4_checks_both_documents_not_just_first():
    correct = float(calculator.emi(500000, "11.5", 60))
    fields = loan_pair(s_emi=correct + 3000, a_emi=correct + 3000)
    assert rule_ids(fields).count("R4") == 2


def test_r5_tenure_mismatch_info_only():
    fields = loan_pair(a_tenure=72)
    assert rule_ids(fields) == ["R5"]
    finding = by_rule(fields, "R5")[0]
    assert finding.severity == "info" and finding.impact_inr is None


def test_r10_missing_and_low_confidence_never_pass():
    fields = loan_pair(s_extra={"emi_inr": None})
    r10 = by_rule(fields, "R10")
    assert len(r10) == 1 and r10[0].severity == "needs_check"
    assert "EMI" in r10[0].title
    assert "R4" not in rule_ids(fields)


def test_low_confidence_rate_does_not_fire_r1_but_flags_r10():
    fields = loan_pair()
    for f in fields:
        if f.doc_id == "s1" and f.field == "interest_rate_percent_per_annum":
            f.confidence = 0.5
            f.status = "low_confidence"
    assert "R1" not in rule_ids(fields)  # same stated rate, but unverifiable anyway
    assert "R10" in rule_ids(fields)


def test_rent_traps_r6_r7_r8():
    fields = (
        doc("ra1", "rent_agreement", {
            "document_type": "rent_agreement", "monthly_rent_inr": 20000,
            "security_deposit_inr": 60000, "escalation_percent_per_annum": 5,
            "agreement_start_date": "2025-01-01",
        })
        + doc("rr1", "rent_receipt", {
            "document_type": "rent_receipt", "monthly_rent_inr": 24000,
            "agreement_start_date": "2026-01-01",
        }, page=1)
    )
    assert set(rule_ids(fields)) == {"R6", "R7", "R8"}
    assert by_rule(fields, "R7")[0].severity == "info"
    # 365 days / 365.25 = 0.9993 years at 5% -> expected ₹20,999.30, diff ₹3,000.70
    assert by_rule(fields, "R8")[0].impact_inr == Decimal("3000.70")
    # R6 reports the raw gap but R8 owns the counted impact (no double-count).
    assert by_rule(fields, "R6")[0].impact_inr is None
    assert findings.assemble(fields).total_impact_inr == Decimal("3000.70")


def test_rent_clean_escalation_no_false_positive():
    fields = (
        doc("ra1", "rent_agreement", {
            "document_type": "rent_agreement", "monthly_rent_inr": 20000,
            "security_deposit_inr": 40000, "escalation_percent_per_annum": 5,
            "agreement_start_date": "2025-01-01",
        })
        + doc("rr1", "rent_receipt", {
            "document_type": "rent_receipt", "monthly_rent_inr": 21000,
            "agreement_start_date": "2026-01-01",
        })
    )
    assert evaluate(fields) == []


def test_unknown_document_classify_only():
    fields = doc("u1", "unknown", {
        "document_type": "unknown", "principal_amount_inr": 500000,
        "interest_rate_percent_per_annum": 11.5, "emi_inr": 10996.30,
    })
    found = evaluate(fields)
    assert [f.rule_id for f in found] == ["CLASSIFY"]
    assert found[0].severity == "needs_check"


def test_findings_total_and_ranking():
    result = findings.assemble(loan_pair(s_rate=11.5, a_rate=14))
    assert result.total_impact_inr == Decimal("38269.80")
    assert result.findings[0].rule_id == "R1"
    assert result.lender_questions  # templated, non-empty
    as_dict = result.to_dict()
    assert as_dict["total_impact_inr"] == "38269.80"
    assert as_dict["findings"][0]["impact_inr"] == "38269.80"


def test_r11_balance_due_info_finding():
    fields = doc("rr9", "rent_receipt", {
        "document_type": "rent_receipt", "monthly_rent_inr": 30000,
        "amount_received_inr": 100000, "balance_due_inr": 100000,
    })
    found = evaluate(fields)
    assert [f.rule_id for f in found] == ["R11"]
    assert found[0].severity == "info"
    assert found[0].impact_inr is None  # balance due is not summed as extra impact
    result = findings.assemble(fields)
    assert result.total_impact_inr == Decimal("0")
