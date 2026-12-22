"""Extract result + annotations -> list[FieldValue]. Pure functions, no I/O."""
from dataclasses import dataclass, field as dc_field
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
    for name, value in result.items():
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
    return fields
