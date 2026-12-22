"""Extract schema (BUILD_PLAN §5.2, verbatim) + API request/response models."""
from pydantic import BaseModel, Field

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "document_type": {"type": "string", "description": "One of: sanction_letter, loan_agreement, bank_statement, rent_agreement, rent_receipt, unknown"},
        "lender_name": {"type": "string", "description": "Bank/NBFC/landlord name, exactly as printed"},
        "borrower_name": {"type": "string", "description": "Applicant/borrower/tenant name"},
        "principal_amount_inr": {"type": "number", "description": "Loan principal sanctioned, in INR, number only"},
        "interest_rate_percent_per_annum": {"type": "number", "description": "Annual interest rate as a percent number, e.g. 11.5 means 11.5%"},
        "processing_fee_inr": {"type": "number", "description": "One-time processing fee in INR"},
        "prepayment_penalty_percent": {"type": "number", "description": "Prepayment/foreclosure penalty as percent number, if stated"},
        "late_fee_inr": {"type": "number", "description": "Late payment fee in INR, if stated"},
        "tenure_months": {"type": "number", "description": "Loan tenure in months"},
        "emi_inr": {"type": "number", "description": "Stated monthly EMI in INR"},
        "monthly_rent_inr": {"type": "number", "description": "Monthly rent in INR (rent documents)"},
        "security_deposit_inr": {"type": "number", "description": "Security deposit in INR (rent documents)"},
        "escalation_percent_per_annum": {"type": "number", "description": "Annual rent escalation percent (rent documents)"},
        "lock_in_months": {"type": "number", "description": "Lock-in period in months, if stated"},
        "notice_period_days": {"type": "number", "description": "Notice period in days, if stated"},
        "agreement_start_date": {"type": "string", "description": "Start date as YYYY-MM-DD"},
        "total_charges_inr": {"type": "number", "description": "Sum of all charges/fees listed in a statement, in INR"},
        "rent_period_months": {"type": "number", "description": "Number of months covered by a rent receipt or rent amount, counted inclusively from any stated period (for example April 2022 to September 2022 is 6 months). Use 1 for a one-month receipt."},
        "rent_for_period_inr": {"type": "number", "description": "Rent amount for the WHOLE period covered, in INR, number only, excluding separable water/electricity/tax-type charges if they are listed separately. For a one-month receipt this equals the monthly rent."},
        "amount_received_inr": {"type": "number", "description": "Amount actually received or paid according to the document, in INR, number only"},
        "balance_due_inr": {"type": "number", "description": "Balance amount still due according to the document, in INR, number only"},
    },
}


class AskTextRequest(BaseModel):
    session_id: str
    question: str = Field(min_length=1, max_length=1000)
