"""Deterministic cross-document checks R1-R11. Pure functions, no I/O.

Missing or low-confidence inputs never produce a match/pass; critical gaps
surface as needs_check findings (R10). Wording never claims illegality.
"""
from dataclasses import dataclass, field as dc_field
from datetime import date
from decimal import Decimal, InvalidOperation

from . import calculator


@dataclass
class Finding:
    rule_id: str
    severity: str  # high | medium | info | needs_check
    title: str
    detail: str
    impact_inr: Decimal | None
    citations: list[dict] = dc_field(default_factory=list)
    lender_question: str = ""

    def to_dict(self):
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "title": self.title,
            "detail": self.detail,
            "impact_inr": str(self.impact_inr) if self.impact_inr is not None else None,
            "citations": list(self.citations),
            "lender_question": self.lender_question,
        }


def _dec(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _usable(fv):
    return fv is not None and fv.value is not None and fv.status == "ok"


def _fmt_money(value):
    return f"₹{Decimal(value):,.2f}"


def _fmt_pct(value):
    return f"{Decimal(value):f}%"


def _citation(fv):
    if fv is None:
        return {"doc_id": "", "field": "", "page_num": None, "filename": "", "bbox_norm": None}
    page = fv.sources[0].page_num if fv.sources else None
    filename = fv.sources[0].filename if fv.sources else ""
    bbox = fv.sources[0].bbox_norm if fv.sources else None
    return {"doc_id": fv.doc_id, "field": fv.field, "page_num": page, "filename": filename, "bbox_norm": bbox}


def _doc_map(field_values):
    docs = {}
    for fv in field_values:
        doc = docs.setdefault(fv.doc_id, {"doc_type": fv.doc_type, "fields": {}})
        doc["fields"][fv.field] = fv
        if fv.field == "document_type" and isinstance(fv.value, str) and fv.value:
            doc["doc_type"] = fv.value
    return docs


def _first(docs, doc_type):
    for doc in docs.values():
        if doc["doc_type"] == doc_type:
            return doc
    return None


def _get(doc, field, usable_only=True):
    if doc is None:
        return None
    fv = doc["fields"].get(field)
    if fv is None:
        return None
    if usable_only and not _usable(fv):
        return None
    return fv


def _parse_date(value):
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _expected_rent(agreement, receipt):
    """(expected_rent, years) from agreement rent/escalation + dated receipt, or None."""
    rent_fv = _get(agreement, "monthly_rent_inr")
    esc_fv = _get(agreement, "escalation_percent_per_annum")
    start_fv = _get(agreement, "agreement_start_date")
    receipt_date_fv = _get(receipt, "agreement_start_date")
    if not (rent_fv and esc_fv and start_fv and receipt_date_fv):
        return None
    start, receipt_date = _parse_date(start_fv.value), _parse_date(receipt_date_fv.value)
    if start is None or receipt_date is None or receipt_date < start:
        return None
    years = (receipt_date - start).days / 365.25
    expected = calculator.grown_amount(rent_fv.value, esc_fv.value, years)
    return expected, years


def _explained_by_escalation(agreement, receipt):
    receipt_rent = _dec(_get(receipt, "monthly_rent_inr").value) if _get(receipt, "monthly_rent_inr") else None
    if receipt_rent is None:
        return False
    dated = _expected_rent(agreement, receipt)
    if dated is not None:
        expected, _years = dated
        return abs(receipt_rent - expected) <= expected * Decimal("0.01")
    rent_fv = _get(agreement, "monthly_rent_inr")
    esc_fv = _get(agreement, "escalation_percent_per_annum")
    if not (rent_fv and esc_fv):
        return False
    for years in range(0, 11):
        expected = calculator.grown_amount(rent_fv.value, esc_fv.value, years)
        if abs(receipt_rent - expected) <= expected * Decimal("0.01"):
            return True
    return False


def _latest_receipt(docs):
    receipts = [d for d in docs.values() if d["doc_type"] == "rent_receipt"]
    if not receipts:
        return None

    def sort_key(doc):
        fv = _get(doc, "agreement_start_date")
        parsed = _parse_date(fv.value) if fv else None
        return parsed or date.min

    return sorted(receipts, key=sort_key)[-1]


EXPECTED_CRITICAL = {
    "sanction_letter": ["principal_amount_inr", "interest_rate_percent_per_annum", "emi_inr"],
    "loan_agreement": ["principal_amount_inr", "interest_rate_percent_per_annum", "emi_inr"],
    "rent_agreement": ["monthly_rent_inr"],
    "rent_receipt": ["monthly_rent_inr"],
    "bank_statement": [],
}

HUMAN_FIELD = {
    "principal_amount_inr": "principal amount",
    "interest_rate_percent_per_annum": "interest rate",
    "emi_inr": "EMI",
    "monthly_rent_inr": "monthly rent",
}


def evaluate(field_values):
    docs = _doc_map(field_values)
    findings = []
    sanction = _first(docs, "sanction_letter")
    agreement = _first(docs, "loan_agreement")
    statement = _first(docs, "bank_statement")
    rent_agreement = _first(docs, "rent_agreement")
    receipt = _latest_receipt(docs)

    def add(rule_id, severity, title, detail, impact, citations, question):
        findings.append(Finding(rule_id, severity, title, detail, impact, citations, question))

    # Classification
    for doc in docs.values():
        if doc["doc_type"] == "unknown":
            dt_fv = doc["fields"].get("document_type")
            add(
                "CLASSIFY", "needs_check", "Could not classify this document",
                "This document could not be classified, so it was not cross-checked. "
                "Please share a clearer copy or the document type.",
                None, [_citation(dt_fv)] if dt_fv else [],
                "Please confirm what type of document this is, and share a clearer copy if possible.",
            )

    r1_fired = False
    # R1 interest-rate mismatch
    s_rate, a_rate = _get(sanction, "interest_rate_percent_per_annum"), _get(agreement, "interest_rate_percent_per_annum")
    if s_rate and a_rate:
        s_val, a_val = _dec(s_rate.value), _dec(a_rate.value)
        if s_val is not None and a_val is not None and abs(a_val - s_val) > Decimal("0.05"):
            principal_fv = _get(sanction, "principal_amount_inr") or _get(agreement, "principal_amount_inr")
            tenure_fv = _get(sanction, "tenure_months") or _get(agreement, "tenure_months")
            impact = None
            extra_txt = ""
            if principal_fv and tenure_fv and _dec(principal_fv.value) is not None and _dec(tenure_fv.value) is not None and _dec(tenure_fv.value) > 0:
                impact = calculator.extra_cost_of_rate(principal_fv.value, s_val, a_val, int(_dec(tenure_fv.value)))
                extra_txt = f" Extra interest over the tenure at the agreement rate: {_fmt_money(impact)}."
            add(
                "R1", "high", "Interest rate differs between documents",
                f"Sanction letter says {_fmt_pct(s_val)}, loan agreement says {_fmt_pct(a_val)}.{extra_txt} "
                "Please ask the lender to confirm the correct rate in writing.",
                impact, [_citation(s_rate), _citation(a_rate)],
                f"Please confirm in writing whether the interest rate is {_fmt_pct(s_val)} (sanction letter) or {_fmt_pct(a_val)} (loan agreement), and honour the sanctioned rate.",
            )
            r1_fired = True

    # R2 principal mismatch
    s_principal, a_principal = _get(sanction, "principal_amount_inr"), _get(agreement, "principal_amount_inr")
    if s_principal and a_principal and _dec(s_principal.value) is not None and _dec(a_principal.value) is not None:
        diff = abs(_dec(a_principal.value) - _dec(s_principal.value))
        if diff > Decimal("1"):
            add(
                "R2", "high", "Loan amount differs between documents",
                f"Sanction letter principal is {_fmt_money(_dec(s_principal.value))}, loan agreement says {_fmt_money(_dec(a_principal.value))}. Please ask the lender to confirm the correct amount in writing.",
                diff, [_citation(s_principal), _citation(a_principal)],
                "Please confirm in writing which principal amount is correct, and correct the other document.",
            )

    # R3 hidden fee (present in agreement/statement, absent from sanction letter)
    fee_fields = [
        ("processing_fee_inr", "Processing fee", True),
        ("late_fee_inr", "Late fee", True),
        ("prepayment_penalty_percent", "Prepayment penalty", False),
    ]
    for subject, subject_name in [(agreement, "loan agreement"), (statement, "bank statement")]:
        if subject is None or sanction is None:
            continue
        for field_name, label, is_inr in fee_fields:
            # Dedupe: late-fee/prepayment hidden terms in the agreement are
            # reported once by R9; R3 covers processing fees everywhere and
            # late/prepayment fees appearing in a bank statement.
            if subject_name == "loan agreement" and field_name in ("late_fee_inr", "prepayment_penalty_percent"):
                continue
            subject_fv = _get(subject, field_name)
            sanction_fv = sanction["fields"].get(field_name)
            if subject_fv and (sanction_fv is None or sanction_fv.value is None) and _dec(subject_fv.value) is not None:
                shown = _fmt_money(_dec(subject_fv.value)) if is_inr else _fmt_pct(_dec(subject_fv.value))
                # Single impact owner: the processing fee is counted here; the
                # late fee is counted once by R9 (same charge, not double-counted).
                impact = _dec(subject_fv.value) if field_name == "processing_fee_inr" else None
                add(
                    "R3", "high" if is_inr else "medium", f"{label} not in sanction letter",
                    f"A {label.lower()} of {shown} appears in the {subject_name} but not in the sanction letter. Please ask the lender to explain this charge in writing.",
                    impact, [_citation(subject_fv)],
                    f"Please explain in writing why the {label.lower()} of {shown} is charged when it is not mentioned in the sanction letter.",
                )

    # R9 hidden term (prepayment penalty / late fee in agreement, absent in sanction)
    if agreement is not None and sanction is not None:
        for field_name, label, is_inr in [
            ("late_fee_inr", "Late fee", True),
            ("prepayment_penalty_percent", "Prepayment penalty", False),
        ]:
            subject_fv = _get(agreement, field_name)
            sanction_fv = sanction["fields"].get(field_name)
            if subject_fv and (sanction_fv is None or sanction_fv.value is None) and _dec(subject_fv.value) is not None:
                if is_inr:
                    detail = (
                        f"The loan agreement charges a late fee of {_fmt_money(_dec(subject_fv.value))}, not mentioned in the sanction letter. "
                        "The amount shown is for one late payment and is counted once in the total; please ask the lender to confirm this term in writing."
                    )
                    impact = _dec(subject_fv.value)
                else:
                    detail = (
                        f"The loan agreement states a prepayment penalty of {_fmt_pct(_dec(subject_fv.value))}, not mentioned in the sanction letter. "
                        "The rupee impact depends on how much is prepaid early; please ask the lender to confirm this term in writing."
                    )
                    impact = None
                add(
                    "R9", "medium", f"{label} term not in sanction letter", detail, impact,
                    [_citation(subject_fv)],
                    f"Please confirm in writing whether the {label.lower()} in the loan agreement applies, since it is not in the sanction letter.",
                )

    # R4 EMI mismatch (stated vs recomputed within the same document)
    for doc, doc_name in [(agreement, "loan agreement"), (sanction, "sanction letter")]:
        if doc is None:
            continue
        p_fv = _get(doc, "principal_amount_inr")
        r_fv = _get(doc, "interest_rate_percent_per_annum")
        t_fv = _get(doc, "tenure_months")
        e_fv = _get(doc, "emi_inr")
        if p_fv and r_fv and t_fv and e_fv and all(
            _dec(x.value) is not None for x in (p_fv, r_fv, t_fv, e_fv)
        ):
            recomputed = calculator.emi(p_fv.value, r_fv.value, t_fv.value)
            stated = _dec(e_fv.value)
            diff = abs(stated - recomputed)
            if diff > max(stated * Decimal("0.01"), Decimal("500")):
                tenure = _dec(t_fv.value)
                # Single impact owner: when R1 already priced the rate gap over
                # the tenure, R4 reports the EMI discrepancy without re-counting
                # the same interest in the total.
                r4_impact = None if r1_fired else diff * tenure
                counted_txt = (
                    " This amount is already counted in the interest-rate finding above, so it is not added again in the total."
                    if r1_fired else ""
                )
                add(
                    "R4", "high", "EMI does not match the loan numbers",
                    f"In the {doc_name}, the stated EMI is {_fmt_money(stated)} but the principal, rate and tenure work out to {_fmt_money(recomputed)}. The monthly difference over {int(tenure)} months is {_fmt_money(diff * tenure)}.{counted_txt} Please ask the lender to confirm the correct EMI in writing.",
                    r4_impact, [_citation(e_fv), _citation(p_fv), _citation(r_fv), _citation(t_fv)],
                    "Please confirm in writing the correct EMI, since the stated EMI does not match the principal, interest rate and tenure in the document.",
                )

    # R5 tenure mismatch
    s_tenure, a_tenure = _get(sanction, "tenure_months"), _get(agreement, "tenure_months")
    if s_tenure and a_tenure and _dec(s_tenure.value) != _dec(a_tenure.value):
        add(
            "R5", "info", "Tenure differs between documents",
            f"Sanction letter tenure is {s_tenure.value} months, loan agreement says {a_tenure.value} months. Please ask the lender to confirm the correct tenure in writing.",
            None, [_citation(s_tenure), _citation(a_tenure)],
            "Please confirm in writing the correct tenure, since the sanction letter and loan agreement differ.",
        )

    # R6 rent mismatch (agreement vs receipt/statement), unless escalation explains it
    agreement_rent = _get(rent_agreement, "monthly_rent_inr")
    if agreement_rent:
        for other, other_name in [(receipt, "rent receipt"), (statement, "bank statement")]:
            if other is None or other is rent_agreement:
                continue
            other_rent = _get(other, "monthly_rent_inr")
            if not other_rent or _dec(other_rent.value) is None or _dec(agreement_rent.value) is None:
                continue
            diff = abs(_dec(other_rent.value) - _dec(agreement_rent.value))
            if diff <= Decimal("1"):
                continue
            if other_name == "rent receipt" and _explained_by_escalation(rent_agreement, other):
                continue
            # Single impact owner: when an escalation clause exists, R8 carries
            # the escalation-adjusted impact; R6 then reports the raw difference
            # as info-only impact (None) to avoid double-counting one overcharge.
            escalation_owned = (
                other_name == "rent receipt"
                and _get(rent_agreement, "escalation_percent_per_annum") is not None
            )
            add(
                "R6", "medium", "Monthly rent differs between documents",
                f"Rent agreement rent is {_fmt_money(_dec(agreement_rent.value))} per month, but the {other_name} shows {_fmt_money(_dec(other_rent.value))}. Please ask the landlord to confirm the correct rent in writing.",
                None if escalation_owned else diff,
                [_citation(agreement_rent), _citation(other_rent)],
                "Please confirm in writing the correct monthly rent, since the documents differ.",
            )

    # R7 deposit flag
    if rent_agreement is not None:
        deposit_fv = _get(rent_agreement, "security_deposit_inr")
        rent_fv = _get(rent_agreement, "monthly_rent_inr")
        if deposit_fv and rent_fv and _dec(deposit_fv.value) is not None and _dec(rent_fv.value) is not None and _dec(deposit_fv.value) > 2 * _dec(rent_fv.value):
            add(
                "R7", "info", "Security deposit is more than twice the monthly rent",
                f"The security deposit is {_fmt_money(_dec(deposit_fv.value))} against rent of {_fmt_money(_dec(rent_fv.value))} per month. Please ask the landlord to explain the deposit amount in writing.",
                _dec(deposit_fv.value), [_citation(deposit_fv), _citation(rent_fv)],
                "Please explain in writing why the security deposit is more than twice the monthly rent.",
            )

    # R8 escalation check
    if rent_agreement is not None and receipt is not None:
        dated = _expected_rent(rent_agreement, receipt)
        receipt_rent = _get(receipt, "monthly_rent_inr")
        esc_fv = _get(rent_agreement, "escalation_percent_per_annum")
        if dated is not None and receipt_rent and esc_fv and _dec(receipt_rent.value) is not None and _dec(esc_fv.value) is not None:
            expected, years = dated
            actual = _dec(receipt_rent.value)
            diff = abs(actual - expected)
            if diff > expected * Decimal("0.01"):
                add(
                    "R8", "medium", "Rent does not match the agreed escalation",
                    f"At {_fmt_pct(_dec(esc_fv.value))} annual escalation for about {years:.1f} years, rent should be about {_fmt_money(expected)} per month, but the rent receipt shows {_fmt_money(actual)}. Please ask the landlord to explain the difference in writing.",
                    diff, [_citation(receipt_rent), _citation(esc_fv)],
                    "Please confirm in writing the rent after escalation, since the receipt does not match the agreed escalation.",
                )

    # R10 unverifiable critical field
    for doc in docs.values():
        expected_fields = EXPECTED_CRITICAL.get(doc["doc_type"], [])
        for field_name in expected_fields:
            fv = doc["fields"].get(field_name)
            if fv is None or fv.value is None or fv.status != "ok":
                label = HUMAN_FIELD.get(field_name, field_name.replace("_", " "))
                reason = "was not found in the document" if fv is None or fv.value is None else "could not be read confidently"
                add(
                    "R10", "needs_check", f"Could not verify {label}",
                    f"The {label} in this {doc['doc_type'].replace('_', ' ')} {reason}, so it cannot be cross-checked. Please share a clearer copy or confirm this figure in writing.",
                    None, [_citation(fv)] if fv is not None else [],
                    f"Please confirm the {label} in writing, since it could not be verified from the document.",
                )

    # R11 balance due shown on a document (info only; not summed as extra impact)
    for doc in docs.values():
        balance_fv = _get(doc, "balance_due_inr")
        if balance_fv and _dec(balance_fv.value) is not None and _dec(balance_fv.value) > 0:
            received_fv = _get(doc, "amount_received_inr")
            received_txt = (
                f" Amount received shown: {_fmt_money(_dec(received_fv.value))}."
                if received_fv else ""
            )
            citations = [_citation(balance_fv)]
            if received_fv:
                citations.append(_citation(received_fv))
            add(
                "R11", "info", "Balance due shown on document",
                f"This document shows a balance due of {_fmt_money(_dec(balance_fv.value))}.{received_txt} "
                "Please ask for confirmation in writing of what is paid and what remains.",
                None, citations,
                "Please confirm in writing the amount received and the balance still due shown on this document.",
            )

    return findings
