"""Extract result + annotations -> list[FieldValue]. Pure functions, no I/O."""
from dataclasses import dataclass, field as dc_field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .config import LOW_CONFIDENCE


@dataclass
class Source:
    filename: str
    page_num: int | None
    bbox_norm: list[float] | None = None


@dataclass
class FieldValue:
    doc_id: str
    doc_type: str
    field: str
    value: Any | None
    confidence: float
    sources: list[Source] = dc_field(default_factory=list)
    status: str = "missing"  # ok | missing | low_confidence


NUMERIC_FIELDS = {
    "principal_amount_inr", "processing_fee_inr", "late_fee_inr", "emi_inr",
    "monthly_rent_inr", "security_deposit_inr", "total_charges_inr",
    "rent_for_period_inr", "amount_received_inr", "balance_due_inr",
    "interest_rate_percent_per_annum", "prepayment_penalty_percent",
    "escalation_percent_per_annum", "tenure_months", "lock_in_months",
    "notice_period_days", "rent_period_months",
}


def _coerce_numeric(field, value):
    """Parse extractor strings like '₹5,00,000' / '11.5%' into float.

    Returns (value, ok). Unparseable values for known numeric fields are
    treated as missing downstream rather than crashing the rules engine.
    """
    if field not in NUMERIC_FIELDS or isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, bool):
            return None, False
        return value, True
    if not isinstance(value, str):
        return value, True
    cleaned = (
        value.replace("₹", "").replace("Rs.", "").replace("INR", "")
        .replace(",", "").replace("%", "").strip()
    )
    if not cleaned:
        return None, False
    try:
        return float(cleaned), True
    except ValueError:
        return None, False


def _parse_sources(raw_sources, fallback_filename):
    sources = []
    if not isinstance(raw_sources, list):
        return sources
    for raw in raw_sources:
        if not isinstance(raw, dict):
            continue
        page = raw.get("page_num")
        try:
            page_num = int(page) if page is not None else None
        except (TypeError, ValueError):
            page_num = None
        bbox = raw.get("bbox_norm")
        if isinstance(bbox, list):
            try:
                bbox = [float(x) for x in bbox]
            except (TypeError, ValueError):
                bbox = None
        else:
            bbox = None
        # Live API also returns extra keys (document_id, region_norm); ignore them.
        sources.append(
            Source(
                filename=str(raw.get("filename") or fallback_filename or ""),
                page_num=page_num,
                bbox_norm=bbox,
            )
        )
    return sources


def normalize_result(doc_id, result, annotations=None, filename=None, doc_type=None):
    result = result or {}
    annotations = annotations or {}
    resolved_type = doc_type
    if not resolved_type:
        dt = result.get("document_type")
        resolved_type = dt if isinstance(dt, str) and dt else "unknown"

    fields = []
    for name, raw_value in result.items():
        value, ok = _coerce_numeric(name, raw_value)
        if not ok:
            value = None
        ann = annotations.get(name) if isinstance(annotations, dict) else None
        ann = ann if isinstance(ann, dict) else {}
        if value is None:
            fields.append(
                FieldValue(
                    doc_id=doc_id,
                    doc_type=resolved_type,
                    field=name,
                    value=None,
                    confidence=0.0,
                    sources=[],
                    status="missing",
                )
            )
            continue
        try:
            confidence = float(ann.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        status = "low_confidence" if confidence < LOW_CONFIDENCE else "ok"
        fields.append(
            FieldValue(
                doc_id=doc_id,
                doc_type=resolved_type,
                field=name,
                value=value,
                confidence=confidence,
                sources=_parse_sources(ann.get("sources"), filename),
                status=status,
            )
        )

    # Deterministic derivation: monthly rent from a multi-month period amount.
    # e.g. a receipt covering Apr-Sep 2022 with rent-for-period 180000 over
    # 6 months yields a derived monthly rent of 30000. This is code dividing
    # two extracted numbers (confidence = the weaker of the two, citations =
    # the period-amount sources) — never an extractor/LLM invention. A directly
    # extracted monthly rent, when present, is never overridden.
    by_field = {f.field: f for f in fields}
    monthly = by_field.get("monthly_rent_inr")
    if monthly is None or monthly.value is None:
        amount = by_field.get("rent_for_period_inr")
        months_fv = by_field.get("rent_period_months")
        if (
            amount is not None and amount.value is not None
            and months_fv is not None and months_fv.value is not None
        ):
            try:
                amount_dec = Decimal(str(amount.value))
                months_dec = Decimal(str(months_fv.value))
            except InvalidOperation:
                amount_dec = months_dec = None
            if amount_dec is not None and months_dec is not None and months_dec > 0:
                derived = (amount_dec / months_dec).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                confidence = min(amount.confidence, months_fv.confidence)
                status = "ok" if confidence >= LOW_CONFIDENCE else "low_confidence"
                if monthly is None:
                    fields.append(FieldValue(
                        doc_id=doc_id, doc_type=resolved_type, field="monthly_rent_inr",
                        value=float(derived), confidence=confidence,
                        sources=list(amount.sources), status=status,
                    ))
                else:
                    monthly.value = float(derived)
                    monthly.confidence = confidence
                    monthly.sources = list(amount.sources)
                    monthly.status = status
    return fields
