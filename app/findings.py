"""Finding assembly: severity/impact ranking, totals, templated lender questions."""
from dataclasses import dataclass
from decimal import Decimal

from . import rules

SEVERITY_RANK = {"high": 0, "medium": 1, "needs_check": 2, "info": 3}


@dataclass
class FindingsResult:
    findings: list
    total_impact_inr: Decimal
    lender_questions: list

    def to_dict(self):
        return {
            "findings": [f.to_dict() for f in self.findings],
            "total_impact_inr": str(self.total_impact_inr),
            "lender_questions": list(self.lender_questions),
        }


def template_questions(findings):
    questions, seen = [], set()
    for finding in findings:
        q = (finding.lender_question or "").strip()
        if q and q not in seen:
            seen.add(q)
            questions.append(q)
    return questions


def assemble(field_values):
    findings = rules.evaluate(field_values)
    # Stable two-pass sort: severity first, then impact descending (None last).
    findings.sort(key=lambda f: SEVERITY_RANK.get(f.severity, 99))
    findings.sort(
        key=lambda f: f.impact_inr if f.impact_inr is not None else Decimal("-Infinity"),
        reverse=True,
    )
    total = sum(
        (f.impact_inr for f in findings if f.severity in ("high", "medium") and f.impact_inr is not None),
        Decimal("0"),
    )
    return FindingsResult(
        findings=findings,
        total_impact_inr=total,
        lender_questions=template_questions(findings),
    )
