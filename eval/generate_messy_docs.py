"""Generate 'messy' robustness samples: a 3-page loan agreement PDF and a
rotated, blurred, JPEG-compressed photo-style rent receipt.

These are NOT part of the 24-case eval set (which is clean 1-page documents);
they exist to probe real-world extraction robustness. Ground truth is written
to samples/messy/ground_truth_messy.json. All names/values are synthetic.
Run: .venv/bin/python eval/generate_messy_docs.py
"""
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.calculator import emi as calc_emi  # noqa: E402

OUT = ROOT / "samples" / "messy"

LOAN = {
    "document_type": "loan_agreement",
    "lender_name": "North Bank",
    "borrower_name": "Priya Nair",
    "principal_amount_inr": 750000,
    "interest_rate_percent_per_annum": 12.5,
    "processing_fee_inr": 6000,
    "prepayment_penalty_percent": 1.5,
    "late_fee_inr": 750,
    "tenure_months": 84,
}
LOAN["emi_inr"] = float(calc_emi(LOAN["principal_amount_inr"], LOAN["interest_rate_percent_per_annum"], LOAN["tenure_months"]))

PHOTO_RECEIPT = {
    "document_type": "rent_receipt",
    "lender_name": "Meena Rao",
    "borrower_name": "Aarav Shah",
    "rent_period_months": 3,
    "rent_for_period_inr": 54000,
    "amount_received_inr": 50000,
    "balance_due_inr": 7600,
}


def make_multipage_pdf(path):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawCentredString(A4[0] / 2, 24, f"SAMPLE - generated for hackathon demo  |  page {doc.page}")
        canvas.restoreState()

    def table(rows):
        t = Table(rows, colWidths=[80 * mm, 80 * mm])
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.5, "#333333"),
                               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        return t

    story = [
        Paragraph("Loan Agreement - SAMPLE", styles["Title"]),
        Paragraph("Document type: loan_agreement", styles["BodyText"]),
        table([
            ["Lender", LOAN["lender_name"]], ["Borrower", LOAN["borrower_name"]],
            ["Principal amount in INR", "750000.00"],
        ]),
        PageBreak(),
        Paragraph("Charges and tenure", styles["Heading2"]),
        table([
            ["Interest rate percent per annum", "12.5"],
            ["Processing fee in INR", "6000.00"],
            ["Late fee in INR", "750.00"],
            ["Prepayment penalty percent", "1.5"],
        ]),
        PageBreak(),
        Paragraph("Repayment schedule", styles["Heading2"]),
        table([
            ["Tenure months", "84"],
            ["EMI in INR per month", f"{LOAN['emi_inr']:.2f}"],
        ]),
        Spacer(1, 10 * mm),
        Paragraph("Both parties agree to the terms above. Signed: ______________________", styles["BodyText"]),
    ]
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                      topMargin=18 * mm, bottomMargin=18 * mm,
                      title="SAMPLE multipage loan agreement").build(
        story, onFirstPage=footer, onLaterPages=footer)


def make_photo_jpg(path):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    def fnt(size, bold=False):
        candidates = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf"] if bold else \
            ["/System/Library/Fonts/Supplemental/Arial.ttf"]
        candidates.append("/System/Library/Fonts/Helvetica.ttc")
        for cand in candidates:
            if Path(cand).exists():
                return ImageFont.truetype(cand, size)
        return ImageFont.load_default()

    img = Image.new("RGB", (1400, 1900), (247, 243, 232))
    d = ImageDraw.Draw(img)
    d.rectangle([50, 50, 1350, 1850], outline=(40, 40, 40), width=4)
    lines = [
        ("RENT RECEIPT", fnt(64, bold=True), 90),
        ("", fnt(34), 60),
        ("Landlord: Meena Rao", fnt(38), 60),
        ("Tenant: Aarav Shah", fnt(38), 60),
        ("Property: 22, MG Road, Bengaluru", fnt(38), 60),
        ("Period: January 2025 to March 2025", fnt(38), 70),
        ("Rent for period: Rs. 54,000", fnt(38, bold=True), 60),
        ("Electricity charges: Rs. 3,600", fnt(38), 60),
        ("Total: Rs. 57,600", fnt(38, bold=True), 60),
        ("Received: Rs. 50,000", fnt(38), 60),
        ("Balance due: Rs. 7,600", fnt(38, bold=True), 70),
        ("Date: 05/04/2025", fnt(38), 60),
        ("", fnt(34), 40),
        ("Signature: ____________________", fnt(38), 60),
    ]
    y = 120
    for text, f, gap in lines:
        if text:
            d.text((110, y), text, font=f, fill=(25, 25, 25))
        y += gap + (f.size if text else 0)
    img = img.rotate(1.2, expand=False, fillcolor=(247, 243, 232))
    random.seed(7)
    px = img.load()
    for _ in range(5000):
        x, y = random.randrange(1400), random.randrange(1900)
        shade = random.choice([215, 225, 235])
        px[x, y] = (shade, shade, shade - 5)
    img = img.filter(ImageFilter.GaussianBlur(radius=1.1))
    img.save(path, "JPEG", quality=72)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    pdf = OUT / "multipage_loan_agreement.pdf"
    jpg = OUT / "photo_rent_receipt.jpg"
    make_multipage_pdf(pdf)
    make_photo_jpg(jpg)
    truth = {
        "multipage_loan_agreement.pdf": LOAN,
        "photo_rent_receipt.jpg": PHOTO_RECEIPT,
    }
    (OUT / "ground_truth_messy.json").write_text(json.dumps(truth, indent=2))
    print(f"wrote {pdf} ({pdf.stat().st_size} bytes)")
    print(f"wrote {jpg} ({jpg.stat().st_size} bytes)")
    print(f"ground truth: {OUT / 'ground_truth_messy.json'}")


if __name__ == "__main__":
    main()
