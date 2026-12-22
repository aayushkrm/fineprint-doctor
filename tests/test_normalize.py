import json
from pathlib import Path

from app.normalize import normalize_result

FIXTURE = Path(__file__).parent / "fixtures" / "sample_extract.json"


def _by_field(fields):
    return {f.field: f for f in fields}


def test_normalize_fixture():
    payload = json.loads(FIXTURE.read_text())
    fields = _by_field(normalize_result("doc1", payload["result"], payload["annotations"], filename="sample.pdf"))
    assert fields["document_type"].value == "sanction_letter"
    assert fields["document_type"].doc_type == "sanction_letter"
    # Multiple sources preserved in order
    assert [s.page_num for s in fields["lender_name"].sources] == [1, 2]
    assert fields["lender_name"].status == "ok"
    # Low confidence stays flagged, never silently ok
    assert fields["interest_rate_percent_per_annum"].status == "low_confidence"
    # Null field -> missing, confidence 0, no sources (never treated as zero)
    emi_fv = fields["emi_inr"]
    assert emi_fv.value is None and emi_fv.confidence == 0.0 and emi_fv.sources == []
    assert emi_fv.status == "missing"


def test_normalize_missing_annotations_and_extra_source_keys():
    result = {"document_type": "loan_agreement", "principal_amount_inr": 100000}
    annotations = {
        "principal_amount_inr": {
            "confidence": 0.9,
            "sources": [{"page_num": 3, "filename": "a.pdf", "document_id": "x", "region_norm": [0, 0, 1, 1]}],
        }
    }
    fields = _by_field(normalize_result("doc2", result, annotations))
    assert fields["document_type"].status == "low_confidence"  # no annotation -> confidence 0
    principal = fields["principal_amount_inr"]
    assert principal.status == "ok"
    assert principal.sources[0].page_num == 3
    assert principal.sources[0].bbox_norm is None  # extra keys ignored, not fatal


def test_normalize_empty_payload():
    assert normalize_result("doc3", {}, {}) == []
    assert normalize_result("doc3", None, None) == []


def _period_fields(monthly, amount, months, amount_conf=0.99, months_conf=0.9):
    result = {
        "document_type": "rent_receipt",
        "monthly_rent_inr": monthly,
        "rent_for_period_inr": amount,
        "rent_period_months": months,
    }
    annotations = {
        "document_type": {"confidence": 0.98, "sources": [{"page_num": 1, "filename": "r.pdf"}]},
        "monthly_rent_inr": {"confidence": 0, "sources": []},
        "rent_for_period_inr": {"confidence": amount_conf, "sources": [{"page_num": 1, "filename": "r.pdf", "bbox_norm": [0.1, 0.2, 0.3, 0.4]}]},
        "rent_period_months": {"confidence": months_conf, "sources": [{"page_num": 1, "filename": "r.pdf"}]},
    }
    return _by_field(normalize_result("doc4", result, annotations, filename="r.pdf"))


def test_derived_monthly_rent_from_multi_month_period():
    fields = _period_fields(None, 180000, 6)
    monthly = fields["monthly_rent_inr"]
    assert monthly.value == 30000.0
    assert monthly.status == "ok"
    assert monthly.confidence == 0.9  # weaker of amount/months confidences
    assert monthly.sources[0].page_num == 1  # citation follows the period amount


def test_derived_monthly_rent_not_overriding_direct_value():
    fields = _period_fields(31000, 180000, 6)
    # Direct value present in fixture annotations has confidence 0 in _period_fields;
    # give it a proper annotation inline:
    result = {
        "document_type": "rent_receipt", "monthly_rent_inr": 31000,
        "rent_for_period_inr": 180000, "rent_period_months": 6,
    }
    annotations = {
        "document_type": {"confidence": 0.98, "sources": []},
        "monthly_rent_inr": {"confidence": 0.97, "sources": [{"page_num": 1, "filename": "r.pdf"}]},
        "rent_for_period_inr": {"confidence": 0.99, "sources": []},
        "rent_period_months": {"confidence": 0.9, "sources": []},
    }
    fields = _by_field(normalize_result("doc5", result, annotations, filename="r.pdf"))
    assert fields["monthly_rent_inr"].value == 31000


def test_numeric_coercion_and_junk_handling():
    result = {
        "document_type": "sanction_letter",
        "principal_amount_inr": "₹5,00,000",
        "interest_rate_percent_per_annum": "11.5%",
        "emi_inr": "N/A",
    }
    annotations = {
        "principal_amount_inr": {"confidence": 0.9, "sources": [{"page_num": 1, "filename": "x.pdf"}]},
        "interest_rate_percent_per_annum": {"confidence": 0.9, "sources": []},
        "emi_inr": {"confidence": 0.9, "sources": []},
    }
    fields = _by_field(normalize_result("doc6", result, annotations, filename="x.pdf"))
    assert fields["principal_amount_inr"].value == 500000.0
    assert fields["interest_rate_percent_per_annum"].value == 11.5
    assert fields["emi_inr"].value is None
    assert fields["emi_inr"].status == "missing"


def test_derived_monthly_rent_low_confidence_and_zero_months():
    low = _period_fields(None, 180000, 6, months_conf=0.5)
    assert low["monthly_rent_inr"].status == "low_confidence"
    assert low["monthly_rent_inr"].value == 30000.0
    zero = _period_fields(None, 180000, 0)
    assert zero["monthly_rent_inr"].value is None
    assert zero["monthly_rent_inr"].status == "missing"
