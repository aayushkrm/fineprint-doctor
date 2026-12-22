"""Generate synthetic eval PDFs + ground truth from scenarios.json.

12 scenarios x 2 layout variants (table / paragraph) = 24 cases.
A 'faded' scenario renders low-contrast text (low-quality scan edge case).
The demo_interest_mismatch v1 set is also copied to samples/demo/.
Run: .venv/bin/python eval/generate_docs.py
"""
import json
import shutil
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

LABELS = {
    "document_type": "Document type",
    "lender_name": "Lender",
    "borrower_name": "Borrower",
    "principal_amount_inr": "Principal amount in INR",
    "interest_rate_percent_per_annum": "Interest rate percent per annum",
    "processing_fee_inr": "Processing fee in INR",
    "prepayment_penalty_percent": "Prepayment penalty percent",
    "late_fee_inr": "Late fee in INR",
    "tenure_months": "Tenure months",
    "emi_inr": "EMI in INR per month",
    "monthly_rent_inr": "Monthly rent in INR",
    "security_deposit_inr": "Security deposit in INR",
    "escalation_percent_per_annum": "Escalation percent per annum",
    "lock_in_months": "Lock-in months",
    "notice_period_days": "Notice period days",
    "agreement_start_date": "Start date (YYYY-MM-DD)",
    "total_charges_inr": "Total charges in INR",
}

MONEY = {
    "principal_amount_inr", "processing_fee_inr", "late_fee_inr", "emi_inr",
    "monthly_rent_inr", "security_deposit_inr", "total_charges_inr",
}
PERCENT = {"interest_rate_percent_per_annum", "prepayment_penalty_percent", "escalation_percent_per_annum"}


def format_value(field, value):
    if field in MONEY:
        return f"{float(value):.2f}"
    if field in PERCENT:
        return f"{float(value):g}"
    return str(value)


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#888888"))
    canvas.drawCentredString(A4[0] / 2, 24, f"SAMPLE - generated for hackathon demo  |  page {doc.page}")
    canvas.restoreState()


def render_pdf(path, doc_type, fields, variant, faded=False):
    ink = colors.HexColor("#B9B9B9") if faded else colors.HexColor("#111111")
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("t", parent=styles["Title"], textColor=ink, fontSize=17, spaceAfter=10)
    body_style = ParagraphStyle("b", parent=styles["BodyText"], textColor=ink, fontSize=11, leading=15)
    cell_style = ParagraphStyle("c", parent=styles["BodyText"], textColor=ink, fontSize=11, leading=14)

    story = [Paragraph(f"{doc_type.replace('_', ' ').title()} - SAMPLE", title_style), Spacer(1, 4 * mm)]
    items = [(LABELS.get(k, k), format_value(k, v)) for k, v in fields.items()]
    if variant == "v1_table":
        table = Table(
            [[Paragraph(label, cell_style), Paragraph(value, cell_style)] for label, value in items],
            colWidths=[78 * mm, 82 * mm],
        )
        table.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.5, ink),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(table)
    else:
        for label, value in items:
            story.append(Paragraph(f"{label}: {value}", body_style))
            story.append(Spacer(1, 2 * mm))
    story += [
        Spacer(1, 8 * mm),
        Paragraph("Signed: ______________________ &nbsp;&nbsp; Date: ______________", body_style),
    ]
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                            title=f"SAMPLE {doc_type}", author="FinePrint Doctor eval generator")
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)


def main():
    scenarios = json.loads((HERE / "scenarios.json").read_text())
    assert len(scenarios) == 12, f"expected 12 scenarios, got {len(scenarios)}"
    cases_root = HERE / "cases"
    demo_src = None
    ground_truth = []
    total_docs = 0
    for scenario in scenarios:
        faded = scenario.get("style") == "faded"
        for variant in ("v1_table", "v2_paragraph"):
            case_id = f"{scenario['id']}_{variant}"
            case_dir = cases_root / case_id
            case_dir.mkdir(parents=True, exist_ok=True)
            docs_truth = []
            for docdef in scenario["docs"]:
                fields = dict(docdef["fields"])  # printed values == ground truth, by construction
                render_pdf(case_dir / docdef["filename"], docdef["type"], fields, variant, faded=faded)
                docs_truth.append({"filename": docdef["filename"], "type": docdef["type"], "fields": fields})
                total_docs += 1
            ground_truth.append({
                "case_id": case_id,
                "scenario_id": scenario["id"],
                "variant": variant,
                "style": scenario.get("style", "standard"),
                "docs": docs_truth,
                "expected_findings": scenario.get("expected_findings", []),
            })
            if scenario["id"] == "demo_interest_mismatch" and variant == "v1_table":
                demo_src = case_dir
    assert len(ground_truth) == 24, f"expected 24 cases, got {len(ground_truth)}"
    (HERE / "ground_truth.json").write_text(json.dumps(ground_truth, indent=2))
    demo_dir = ROOT / "samples" / "demo"
    demo_dir.mkdir(parents=True, exist_ok=True)
    for old in demo_dir.glob("*.pdf"):
        old.unlink()
    for pdf in sorted(demo_src.glob("*.pdf")):
        shutil.copy2(pdf, demo_dir / pdf.name)
    print(f"generated {len(ground_truth)} cases, {total_docs} PDFs")
    print(f"ground truth: {HERE / 'ground_truth.json'}")
    print(f"demo set: {demo_dir} ({len(list(demo_dir.glob('*.pdf')))} PDFs)")


if __name__ == "__main__":
    main()
