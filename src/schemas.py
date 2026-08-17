"""Pydantic schemas for invoice, PO, vendor, and run record."""

from __future__ import annotations

from typing import Literal, Optional, Any
from pydantic import BaseModel, Field, ConfigDict


Confidence = Literal["HIGH", "MEDIUM", "LOW"]
CheckVerdict = Literal["PASS", "WARN", "FAIL"]
Decision = Literal["APPROVE", "REVIEW", "REJECT", "PENDING"]
POStatus = Literal["OPEN", "CLOSED", "CANCELLED"]


class LineItem(BaseModel):
    description: str
    quantity: float
    unit_price: float
    line_total: float
    tax_amount: Optional[float] = None


class VendorExtracted(BaseModel):
    name: str
    tax_id: Optional[str] = None
    address: Optional[str] = None
    bank_account: Optional[str] = None


class ExtractedInvoice(BaseModel):
    """What the extraction stage produces from a PDF.

    Field-level provenance is kept in two side maps so the JSON that the LLM
    returns stays flat and easy to validate.
    """
    model_config = ConfigDict(extra="allow")

    invoice_number: str
    invoice_date: str
    due_date: Optional[str] = None
    vendor: VendorExtracted
    currency: str = "INR"
    po_references: list[str] = Field(default_factory=list)
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: float
    tax_total: float
    grand_total: float
    payment_terms: Optional[str] = None

    source_quotes: dict[str, str] = Field(default_factory=dict)
    field_confidence: dict[str, Confidence] = Field(default_factory=dict)


class NormalizedInvoice(ExtractedInvoice):
    """Extracted invoice + resolved vendor lookup."""
    vendor_id: Optional[str] = None
    vendor_match_method: Optional[str] = None
    vendor_fuzzy_score: Optional[float] = None


class POLineItem(BaseModel):
    line_id: str
    description: str
    quantity_ordered: float
    quantity_invoiced: float = 0
    unit_price: float
    line_total: float


class PurchaseOrder(BaseModel):
    po_number: str
    vendor_id: str
    currency: str
    po_amount: float
    remaining_amount: float
    status: POStatus
    valid_from: str
    valid_until: str
    line_items: list[POLineItem] = Field(default_factory=list)


class Vendor(BaseModel):
    vendor_id: str
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    tax_id: Optional[str] = None
    bank_account: Optional[str] = None
    approved: bool = True
    default_currency: str = "INR"


class POCandidate(BaseModel):
    po_number: str
    score: float
    reason: str


class LineItemMatch(BaseModel):
    invoice_line_index: int
    invoice_description: str
    po_line_id: Optional[str] = None
    method: Literal["exact", "ai", "unmatched"] = "unmatched"
    reasoning: Optional[str] = None


class CheckResult(BaseModel):
    name: str
    result: CheckVerdict
    reason: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    reject_worthy: bool = False


class StageStatus(BaseModel):
    status: Literal["ok", "failed", "skipped"] = "ok"
    duration_ms: Optional[float] = None
    error: Optional[str] = None


class RunRecord(BaseModel):
    """Full audit trail for one invoice through the pipeline."""
    model_config = ConfigDict(extra="allow")

    run_id: str
    invoice_file: str
    sha256: str
    ingested_at: str
    pdf_path: Optional[str] = None   # absolute path to the PDF (source or archived)
    extraction_method: Optional[Literal["text", "vision"]] = None   # provenance for audit

    stages: dict[str, StageStatus] = Field(default_factory=dict)

    extracted_invoice: Optional[NormalizedInvoice] = None

    po_candidates: list[POCandidate] = Field(default_factory=list)
    matched_po: Optional[str] = None
    matched_po_reason: Optional[str] = None

    line_item_matches: list[LineItemMatch] = Field(default_factory=list)

    checks: dict[str, CheckResult] = Field(default_factory=dict)

    decision: Decision = "PENDING"
    decision_reasons: list[str] = Field(default_factory=list)
    recommended_action: Optional[str] = None


class PriorInvoiceIndex(BaseModel):
    """Compact record of an already-approved invoice for duplicate detection.

    Kept separate from RunRecord so R5 doesn't have to scan every run file.
    """
    run_id: str
    vendor_id: Optional[str]
    vendor_name: str
    invoice_number: str
    grand_total: float
    invoice_date: str
    approved_at: str
