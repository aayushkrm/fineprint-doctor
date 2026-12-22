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
