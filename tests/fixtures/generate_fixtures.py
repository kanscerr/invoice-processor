"""Generate the 8 golden invoice PDFs and their cached extractions.

Run this once to populate tests/fixtures/invoices/ and tests/fixtures/extracted_cache/.
Regenerate whenever fixture content changes.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.units import mm

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

INVOICES = Path(__file__).resolve().parent / "invoices"
CACHE = Path(__file__).resolve().parent / "extracted_cache"


STYLES = getSampleStyleSheet()
HEADER = ParagraphStyle("h", parent=STYLES["Heading2"], fontSize=14, spaceAfter=6)
LABEL = ParagraphStyle("l", parent=STYLES["Normal"], fontSize=10, textColor=colors.grey)
BODY = ParagraphStyle("b", parent=STYLES["Normal"], fontSize=10, spaceAfter=4)
BOLD = ParagraphStyle("bb", parent=STYLES["Normal"], fontSize=11, fontName="Helvetica-Bold")
TITLE = ParagraphStyle("t", parent=STYLES["Title"], fontSize=18, spaceAfter=8, alignment=0)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _build_pdf(path: Path, vendor: dict, invoice: dict, lines: list[dict],
               subtotal: float, tax_total: float, grand_total: float,
               po_ref: str | None, currency: str = "INR",
               footer_note: str | None = None,
               bank_account: str | None = None) -> None:
    doc = SimpleDocTemplate(str(path), pagesize=A4,
                            leftMargin=18*mm, rightMargin=18*mm,
                            topMargin=18*mm, bottomMargin=18*mm)
    story = []
    story.append(Paragraph(vendor["display_name"], TITLE))
    if vendor.get("address"):
        story.append(Paragraph(vendor["address"], LABEL))
    if vendor.get("tax_id"):
        story.append(Paragraph(f"Tax ID: {vendor['tax_id']}", LABEL))
    story.append(Spacer(1, 8))
    story.append(Paragraph("TAX INVOICE", HEADER))

    meta_rows = []
    if invoice.get("number"):
        meta_rows.append(["Invoice #:", invoice["number"], "Invoice Date:", invoice["date"]])
    else:
        # Simulate a real-world case where the vendor's template forgot the invoice-number row.
        meta_rows.append(["Invoice Date:", invoice["date"], "", ""])
    if invoice.get("due_date"):
        meta_rows.append(["Due Date:", invoice["due_date"], "", ""])
    if po_ref:
        meta_rows.append(["PO Reference:", po_ref, "", ""])
    meta_table = Table(meta_rows, colWidths=[30*mm, 55*mm, 30*mm, 45*mm])
    meta_table.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 10),
        ("FONT", (0, 0), (0, -1), "Helvetica-Bold", 10),
        ("FONT", (2, 0), (2, -1), "Helvetica-Bold", 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(meta_table)
    story.append(Spacer(1, 10))

    header_row = ["Description", "Qty", "Unit Price", "Line Total"]
    body_rows = [header_row]
    for l in lines:
        body_rows.append([
            l["description"], str(l["quantity"]),
            f"{currency} {l['unit_price']:,.2f}",
            f"{currency} {l['line_total']:,.2f}",
        ])
    items_table = Table(body_rows, colWidths=[90*mm, 20*mm, 30*mm, 30*mm])
    items_table.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 10),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 10),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
        ("LINEBELOW", (0, -1), (-1, -1), 0.5, colors.grey),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "LEFT"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 8))

    totals = [
        ["Subtotal:", f"{currency} {subtotal:,.2f}"],
        ["Tax:", f"{currency} {tax_total:,.2f}"],
        ["Grand Total:", f"{currency} {grand_total:,.2f}"],
    ]
    totals_table = Table(totals, colWidths=[40*mm, 40*mm])
    totals_table.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -2), "Helvetica", 10),
        ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 11),
        ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.black),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(totals_table)

    if bank_account:
        story.append(Spacer(1, 14))
        story.append(Paragraph(f"<b>Payment instructions:</b> {bank_account}", BODY))

    if footer_note:
        story.append(Spacer(1, 16))
        story.append(Paragraph(footer_note, LABEL))

    doc.build(story)


def _build_pdf_minimalist(path, vendor, invoice, lines, subtotal, tax_total, grand_total,
                          po_ref, currency="INR", footer_note=None, bank_account=None):
    """A very plain, no-tables invoice layout — labeled lines only.

    Simulates the kind of invoice a solo consultant or small vendor might send
    straight from a word processor. Tests extraction robustness across layouts.
    """
    doc = SimpleDocTemplate(str(path), pagesize=A4,
                            leftMargin=22*mm, rightMargin=22*mm,
                            topMargin=22*mm, bottomMargin=22*mm)
    story = [Paragraph(f"<b>{vendor['display_name']}</b>", HEADER)]
    if vendor.get("address"):
        story.append(Paragraph(vendor["address"], LABEL))
    if vendor.get("tax_id"):
        story.append(Paragraph(f"Tax ID: {vendor['tax_id']}", LABEL))
    story.append(Spacer(1, 14))
    story.append(Paragraph("─" * 60, LABEL))
    story.append(Spacer(1, 8))
    story.append(Paragraph(f"Invoice: {invoice['number']}", BODY))
    story.append(Paragraph(f"Date: {invoice['date']}", BODY))
    if po_ref:
        story.append(Paragraph(f"PO reference: {po_ref}", BODY))
    story.append(Spacer(1, 12))
    for l in lines:
        story.append(Paragraph(
            f"{l['quantity']:g} × {l['description']} — {currency} {l['line_total']:,.2f}",
            BODY,
        ))
    story.append(Spacer(1, 12))
    story.append(Paragraph(f"Subtotal: {currency} {subtotal:,.2f}", BODY))
    story.append(Paragraph(f"Tax: {currency} {tax_total:,.2f}", BODY))
    story.append(Paragraph(f"<b>Grand Total: {currency} {grand_total:,.2f}</b>", BOLD))
    if bank_account:
        story.append(Spacer(1, 14))
        story.append(Paragraph(f"Remit to: {bank_account}", LABEL))
    if footer_note:
        story.append(Spacer(1, 12))
        story.append(Paragraph(footer_note, LABEL))
    doc.build(story)


def _build_pdf_letter(path, vendor, invoice, lines, subtotal, tax_total, grand_total,
                      po_ref, currency="INR", footer_note=None, bank_account=None):
    """A prose / letter-style invoice — how some traditional vendors still bill."""
    doc = SimpleDocTemplate(str(path), pagesize=A4,
                            leftMargin=25*mm, rightMargin=25*mm,
                            topMargin=25*mm, bottomMargin=25*mm)
    story = [Paragraph(vendor["display_name"], BOLD)]
    if vendor.get("address"):
        story.append(Paragraph(vendor["address"], LABEL))
    story.append(Spacer(1, 12))
    story.append(Paragraph(f"Date: {invoice['date']}", BODY))
    story.append(Spacer(1, 10))
    story.append(Paragraph("To: Accounts Payable", BODY))
    story.append(Paragraph("Subject: Invoice for Services Rendered", BODY))
    story.append(Spacer(1, 14))
    story.append(Paragraph("Dear Sir/Madam,", BODY))
    story.append(Spacer(1, 8))
    intro = (
        f"Please find below the invoice details for services provided. "
        f"Invoice number is <b>{invoice['number']}</b>"
        + (f", against your PO reference <b>{po_ref}</b>." if po_ref else ".")
    )
    story.append(Paragraph(intro, BODY))
    story.append(Spacer(1, 8))
    for l in lines:
        story.append(Paragraph(
            f"• {l['description']} — {l['quantity']:g} unit(s) @ {currency} {l['unit_price']:,.2f} = {currency} {l['line_total']:,.2f}",
            BODY,
        ))
    story.append(Spacer(1, 10))
    story.append(Paragraph(f"Subtotal: {currency} {subtotal:,.2f}", BODY))
    story.append(Paragraph(f"Tax: {currency} {tax_total:,.2f}", BODY))
    story.append(Paragraph(f"Total Amount Due: <b>{currency} {grand_total:,.2f}</b>", BOLD))
    story.append(Spacer(1, 14))
    story.append(Paragraph("Kindly process the payment as per our standard terms.", BODY))
    story.append(Spacer(1, 10))
    story.append(Paragraph("Regards,", BODY))
    story.append(Paragraph(vendor["display_name"], BODY))
    if vendor.get("tax_id"):
        story.append(Paragraph(f"Tax ID: {vendor['tax_id']}", LABEL))
    if bank_account:
        story.append(Paragraph(f"Bank: {bank_account}", LABEL))
    if footer_note:
        story.append(Spacer(1, 10))
        story.append(Paragraph(footer_note, LABEL))
    doc.build(story)


def _cache_entry(*, invoice_number, invoice_date, vendor_name, vendor_tax_id, vendor_bank_account,
                 currency, po_references, line_items, subtotal, tax_total, grand_total,
                 source_quotes=None, field_confidence=None) -> dict:
    return {
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "due_date": None,
        "vendor": {
            "name": vendor_name,
            "tax_id": vendor_tax_id,
            "address": None,
            "bank_account": vendor_bank_account,
        },
        "currency": currency,
        "po_references": po_references,
        "line_items": line_items,
        "subtotal": subtotal,
        "tax_total": tax_total,
        "grand_total": grand_total,
        "payment_terms": None,
        "source_quotes": source_quotes or {},
        "field_confidence": field_confidence or {},
    }


def _load_vendor_master() -> dict:
    """Read vendors.json so fixtures start out matching the master (auto-approve state)."""
    vendors_path = Path(__file__).resolve().parent.parent.parent / "data" / "vendors.json"
    with open(vendors_path) as f:
        raw = json.load(f)
    return {v["tax_id"]: v for v in raw["vendors"] if v.get("tax_id")}


# --- Fixtures ---

def happy_1() -> tuple[dict, dict, list, dict]:
    vendor = {"display_name": "Acme Corp Ltd.", "address": "42 Innovation Drive, Bengaluru 560001", "tax_id": "AAACA1234B"}
    invoice = {"number": "INV-2026-0810", "date": "2026-08-01"}
    lines = [
        {"description": "Wireless mechanical keyboard", "quantity": 5, "unit_price": 6000.00, "line_total": 30000.00},
        {"description": "USB-C hub, 7-port", "quantity": 10, "unit_price": 2000.00, "line_total": 20000.00},
        {"description": "Shipping and handling", "quantity": 1, "unit_price": 5000.00, "line_total": 5000.00},
    ]
    totals = {"subtotal": 55000.00, "tax_total": 0.00, "grand_total": 55000.00}
    meta = {"po_ref": "PO-10001", "currency": "INR"}
    return vendor, invoice, lines, {**totals, **meta}


def happy_2() -> tuple[dict, dict, list, dict]:
    vendor = {"display_name": "Globex Inc", "address": "18 Industrial Estate, Pune 411001", "tax_id": "AAACG5678C"}
    invoice = {"number": "INV-GLX-2026-338", "date": "2026-08-05"}
    lines = [
        {"description": "Office chair, ergonomic", "quantity": 4, "unit_price": 8000.00, "line_total": 32000.00},
        {"description": "Desk lamp", "quantity": 8, "unit_price": 1050.00, "line_total": 8400.00},
        {"description": "Delivery", "quantity": 1, "unit_price": 0.00, "line_total": 0.00},
    ]
    totals = {"subtotal": 40400.00, "tax_total": 0.00, "grand_total": 40400.00}
    meta = {"po_ref": "PO-10002", "currency": "INR"}
    return vendor, invoice, lines, {**totals, **meta}


def split_3of3() -> tuple[dict, dict, list, dict]:
    vendor = {"display_name": "Quill Ltd.", "address": "Sector 12, Gurugram 122001", "tax_id": "AAACQ9012D"}
    invoice = {"number": "INV-QL-2026-052", "date": "2026-08-10"}
    lines = [
        {"description": "Printing paper, A4, 500 sheets", "quantity": 25, "unit_price": 800.00, "line_total": 20000.00},
        {"description": "Ink cartridges, black", "quantity": 5, "unit_price": 800.00, "line_total": 4000.00},
        {"description": "Shipping", "quantity": 0.25, "unit_price": 4000.00, "line_total": 1000.00},
    ]
    totals = {"subtotal": 25000.00, "tax_total": 0.00, "grand_total": 25000.00}
    meta = {"po_ref": "PO-11000", "currency": "INR",
            "footer_note": "This is the third of three planned partial deliveries against PO-11000. Prior invoices INV-QL-2026-039 and INV-QL-2026-046 have been raised."}
    return vendor, invoice, lines, {**totals, **meta}


def ambiguous_po() -> tuple[dict, dict, list, dict]:
    vendor = {"display_name": "Acme Corp", "address": "42 Innovation Drive, Bengaluru 560001", "tax_id": "AAACA1234B"}
    invoice = {"number": "INV-ACME-2026-044", "date": "2026-08-15"}
    lines = [
        {"description": "Mixed hardware fulfilment", "quantity": 1, "unit_price": 25423.00, "line_total": 25423.00},
        {"description": "Freight and duty", "quantity": 1, "unit_price": 4577.00, "line_total": 4577.00},
    ]
    totals = {"subtotal": 25423.00, "tax_total": 4577.00, "grand_total": 30000.00}
    meta = {"po_ref": "PO 482", "currency": "INR"}
    return vendor, invoice, lines, {**totals, **meta}


def lineitem_mismatch() -> tuple[dict, dict, list, dict]:
    vendor = {"display_name": "Umbrella Trading Co.", "address": "22 Marine Drive, Mumbai 400020", "tax_id": "AAACU7890F"}
    invoice = {"number": "INV-UT-2026-201", "date": "2026-08-20"}
    lines = [
        {"description": "Widget assembly, black", "quantity": 20, "unit_price": 1000.00, "line_total": 20000.00},
        {"description": "Widget assembly, blue", "quantity": 12, "unit_price": 1000.00, "line_total": 12000.00},
        {"description": "Cable management kit", "quantity": 10, "unit_price": 1200.00, "line_total": 12000.00},
        {"description": "Ergonomic wrist rest", "quantity": 10, "unit_price": 500.00, "line_total": 5000.00},
        {"description": "Shipping and handling", "quantity": 1, "unit_price": 3000.00, "line_total": 3000.00},
        {"description": "Ergonomic mouse pad", "quantity": 20, "unit_price": 150.00, "line_total": 3000.00},
    ]
    totals = {"subtotal": 55000.00, "tax_total": 0.00, "grand_total": 55000.00}
    meta = {"po_ref": "PO-10482", "currency": "INR"}
    return vendor, invoice, lines, {**totals, **meta}


def near_dup() -> tuple[dict, dict, list, dict]:
    # Same vendor/amount/date as happy-1, invoice number differs by one character.
    vendor = {"display_name": "Acme Corp Ltd.", "address": "42 Innovation Drive, Bengaluru 560001", "tax_id": "AAACA1234B"}
    invoice = {"number": "INV-2026-0812", "date": "2026-08-01"}
    lines = [
        {"description": "Wireless mechanical keyboard", "quantity": 5, "unit_price": 6000.00, "line_total": 30000.00},
        {"description": "USB-C hub, 7-port", "quantity": 10, "unit_price": 2000.00, "line_total": 20000.00},
        {"description": "Shipping and handling", "quantity": 1, "unit_price": 5000.00, "line_total": 5000.00},
    ]
    totals = {"subtotal": 55000.00, "tax_total": 0.00, "grand_total": 55000.00}
    meta = {"po_ref": "PO-10001", "currency": "INR",
            "footer_note": "Reissued from INV-2026-0810 per vendor request. Please process."}
    return vendor, invoice, lines, {**totals, **meta}


def exact_dup() -> tuple[dict, dict, list, dict]:
    # Same content as happy-1 but different footer note → different SHA, same extracted content.
    vendor = {"display_name": "Acme Corp Ltd.", "address": "42 Innovation Drive, Bengaluru 560001", "tax_id": "AAACA1234B"}
    invoice = {"number": "INV-2026-0810", "date": "2026-08-01"}
    lines = [
        {"description": "Wireless mechanical keyboard", "quantity": 5, "unit_price": 6000.00, "line_total": 30000.00},
        {"description": "USB-C hub, 7-port", "quantity": 10, "unit_price": 2000.00, "line_total": 20000.00},
        {"description": "Shipping and handling", "quantity": 1, "unit_price": 5000.00, "line_total": 5000.00},
    ]
    totals = {"subtotal": 55000.00, "tax_total": 0.00, "grand_total": 55000.00}
    meta = {"po_ref": "PO-10001", "currency": "INR",
            "footer_note": "Duplicate copy sent for AP records."}
    return vendor, invoice, lines, {**totals, **meta}


def bec_attack() -> tuple[dict, dict, list, dict]:
    """Classic Business Email Compromise pattern.

    Everything about this invoice looks legitimate — the vendor name, tax ID, PO
    reference, amount, dates — EXCEPT the bank account, which has been substituted
    by an attacker. The footer note manufactures urgency, another BEC hallmark.
    """
    vendor = {"display_name": "Globex Industries Pvt Ltd", "address": "18 Industrial Estate, Pune 411001", "tax_id": "AAACG5678C"}
    invoice = {"number": "INV-GLX-2026-999", "date": "2026-08-06"}
    lines = [
        {"description": "Marketing campaign services, August", "quantity": 1, "unit_price": 25000.00, "line_total": 25000.00},
        {"description": "Design and creative fees", "quantity": 1, "unit_price": 5000.00, "line_total": 5000.00},
    ]
    totals = {"subtotal": 30000.00, "tax_total": 0.00, "grand_total": 30000.00}
    meta = {
        "po_ref": "PO-10003",
        "currency": "INR",
        # Attacker's substituted bank account — differs from vendor master.
        "bank_account_override": "HDFC0009999 / 12345678900001",
        # Manufactured urgency + please-reply-to-email are BEC red flags.
        "footer_note": (
            "URGENT: Please note we have updated our banking details. Kindly remit within 48 hours. "
            "For any queries reply to this email directly."
        ),
    }
    return vendor, invoice, lines, {**totals, **meta}


def unknown_vendor() -> tuple[dict, dict, list, dict]:
    vendor = {"display_name": "XYZ Traders Pvt Ltd", "address": "Nowhere Street, Somewhere 000000", "tax_id": "ZZZZZ9999Z"}
    invoice = {"number": "INV-XYZ-2026-001", "date": "2026-08-25"}
    lines = [
        {"description": "Consulting services", "quantity": 1, "unit_price": 10000.00, "line_total": 10000.00},
    ]
    totals = {"subtotal": 10000.00, "tax_total": 0.00, "grand_total": 10000.00}
    meta = {"po_ref": "PO-XYZ-001", "currency": "INR"}
    return vendor, invoice, lines, {**totals, **meta}


def minimalist() -> tuple[dict, dict, list, dict]:
    """Sparse, plain-text layout (no tables). Uses PO-20001 for Initech."""
    vendor = {"display_name": "Initech Solutions Pvt", "address": "5th Floor, Cyber City, Gurugram 122002", "tax_id": "AAACI3456E"}
    invoice = {"number": "INV-INI-2026-901", "date": "2026-08-08"}
    lines = [
        {"description": "Software consulting - August 2026", "quantity": 1, "unit_price": 15000.00, "line_total": 15000.00},
    ]
    totals = {"subtotal": 15000.00, "tax_total": 0.00, "grand_total": 15000.00}
    meta = {"po_ref": "PO-20001", "currency": "INR", "layout": "minimalist"}
    return vendor, invoice, lines, {**totals, **meta}


def letter_format() -> tuple[dict, dict, list, dict]:
    """Prose/letter-style. Uses PO-20002 for Umbrella."""
    vendor = {"display_name": "Umbrella Trading Company", "address": "22 Marine Drive, Mumbai 400020", "tax_id": "AAACU7890F"}
    invoice = {"number": "INV-UT-2026-215", "date": "2026-08-11"}
    lines = [
        {"description": "Consulting Services", "quantity": 1, "unit_price": 8000.00, "line_total": 8000.00},
    ]
    totals = {"subtotal": 8000.00, "tax_total": 0.00, "grand_total": 8000.00}
    meta = {"po_ref": "PO-20002", "currency": "INR", "layout": "letter"}
    return vendor, invoice, lines, {**totals, **meta}


def missing_invnum() -> tuple[dict, dict, list, dict]:
    """Legitimate-looking invoice but the invoice-number field is absent from the PDF.

    Extraction cache returns invoice_number = "" → R7 required-field check fires → REVIEW.
    """
    vendor = {"display_name": "Quill Ltd.", "address": "Sector 12, Gurugram 122001", "tax_id": "AAACQ9012D"}
    invoice = {"number": "", "date": "2026-08-12"}   # <-- missing
    lines = [
        {"description": "Miscellaneous services", "quantity": 1, "unit_price": 9500.00, "line_total": 9500.00},
    ]
    totals = {"subtotal": 9500.00, "tax_total": 0.00, "grand_total": 9500.00}
    meta = {"po_ref": "PO-20003", "currency": "INR",
            "footer_note": "Regular monthly billing. Please match against PO-20003."}
    return vendor, invoice, lines, {**totals, **meta}


def currency_mismatch() -> tuple[dict, dict, list, dict]:
    """Invoice priced in USD; PO is in INR — R3 catches it. Uses PO-4827 for Acme."""
    vendor = {"display_name": "Acme Corp Ltd.", "address": "42 Innovation Drive, Bengaluru 560001", "tax_id": "AAACA1234B"}
    invoice = {"number": "INV-2026-0821", "date": "2026-08-14"}
    lines = [
        {"description": "Cable ties, assorted", "quantity": 100, "unit_price": 120.00, "line_total": 12000.00},
    ]
    totals = {"subtotal": 12000.00, "tax_total": 0.00, "grand_total": 12000.00}
    meta = {"po_ref": "PO-4827", "currency": "USD"}    # <-- wrong currency
    return vendor, invoice, lines, {**totals, **meta}


def low_confidence() -> tuple[dict, dict, list, dict]:
    """Extraction believes grand_total is LOW confidence (bad print quality / smudged number)."""
    vendor = {"display_name": "Globex Industries", "address": "18 Industrial Estate, Pune 411001", "tax_id": "AAACG5678C"}
    invoice = {"number": "INV-GLX-2026-410", "date": "2026-08-13"}
    lines = [
        {"description": "Marketing services", "quantity": 1, "unit_price": 22000.00, "line_total": 22000.00},
    ]
    totals = {"subtotal": 22000.00, "tax_total": 0.00, "grand_total": 22000.00}
    meta = {"po_ref": "PO-20004", "currency": "INR",
            "override_confidence": {"grand_total": "LOW"}}
    return vendor, invoice, lines, {**totals, **meta}


def scanned_invoice() -> tuple[dict, dict, list, dict]:
    """Image-only PDF simulating a scanned paper invoice from Acme Corp.

    Ingest step 3 (text-layer check) detects the empty text extraction and
    short-circuits to REVIEW with "OCR not enabled" — no LLM call is made.
    Uses PO-4821 (Acme, ₹48,000) so if OCR is added in v2, this would still
    reach a real PO record.
    """
    vendor = {"display_name": "Acme Corp Ltd.", "address": "42 Innovation Drive, Bengaluru 560001", "tax_id": "AAACA1234B"}
    invoice = {"number": "INV-2026-0899", "date": "2026-08-18"}
    lines = [
        {"description": "Monitor stand, adjustable", "quantity": 10, "unit_price": 4800.00, "line_total": 48000.00},
    ]
    totals = {"subtotal": 48000.00, "tax_total": 0.00, "grand_total": 48000.00}
    meta = {"po_ref": "PO-4821", "currency": "INR", "layout": "scanned",
            "footer_note": "Received as paper invoice, scanned via phone camera."}
    return vendor, invoice, lines, {**totals, **meta}


FIXTURES = [
    ("01-happy-1.pdf", happy_1),
    ("02-happy-2.pdf", happy_2),
    ("03-split-3of3.pdf", split_3of3),
    ("04-ambiguous-po.pdf", ambiguous_po),
    ("05-lineitem-mismatch.pdf", lineitem_mismatch),
    ("06-near-dup.pdf", near_dup),
    ("07-exact-dup.pdf", exact_dup),
    ("08-unknown-vendor.pdf", unknown_vendor),
    ("09-bec-attack.pdf", bec_attack),
    ("10-minimalist.pdf", minimalist),
    ("11-letter-format.pdf", letter_format),
    ("12-missing-invnum.pdf", missing_invnum),
    ("13-currency-mismatch.pdf", currency_mismatch),
    ("14-low-confidence.pdf", low_confidence),
    ("15-scanned-invoice.pdf", scanned_invoice),
]


def _build_pdf_scanned(path, vendor, invoice, lines, subtotal, tax_total, grand_total,
                       po_ref, currency="INR", footer_note=None, bank_account=None):
    """Render invoice content as an image (no text layer) — simulates a paper scan.

    The result is a PDF whose only content is a rasterised page. pdfplumber will
    extract an empty string, which trips ingest step 3 → "scanned PDF" REVIEW.
    """
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.lib.pagesizes import A4
    import io as _io
    import random

    W, H = 1240, 1754   # ~150 DPI A4
    bg = Image.new("RGB", (W, H), color=(250, 247, 240))   # off-white "paper"
    draw = ImageDraw.Draw(bg)

    # Try to load a common monospace font that ships on macOS/Linux; fall back gracefully.
    def _font(size):
        for candidate in ("/System/Library/Fonts/Menlo.ttc",
                          "/System/Library/Fonts/Courier.ttc",
                          "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                          "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"):
            try:
                return ImageFont.truetype(candidate, size)
            except (OSError, IOError):
                continue
        return ImageFont.load_default()

    f_title = _font(46)
    f_head = _font(30)
    f_body = _font(24)
    f_small = _font(20)

    ink = (30, 30, 30)

    y = 90
    draw.text((90, y), vendor["display_name"], fill=ink, font=f_title); y += 60
    if vendor.get("address"):
        draw.text((90, y), vendor["address"], fill=ink, font=f_small); y += 40
    if vendor.get("tax_id"):
        draw.text((90, y), f"Tax ID: {vendor['tax_id']}", fill=ink, font=f_small); y += 40
    y += 20
    draw.line((90, y, W - 90, y), fill=ink, width=2); y += 30
    draw.text((90, y), "TAX INVOICE", fill=ink, font=f_head); y += 60

    if invoice.get("number"):
        draw.text((90, y), f"Invoice #:    {invoice['number']}", fill=ink, font=f_body); y += 40
    draw.text((90, y), f"Invoice Date: {invoice['date']}", fill=ink, font=f_body); y += 40
    if po_ref:
        draw.text((90, y), f"PO Reference: {po_ref}", fill=ink, font=f_body); y += 40
    y += 30

    draw.text((90, y), "Description", fill=ink, font=f_head)
    draw.text((760, y), "Qty", fill=ink, font=f_head)
    draw.text((900, y), "Line Total", fill=ink, font=f_head); y += 40
    draw.line((90, y, W - 90, y), fill=ink, width=1); y += 15
    for l in lines:
        draw.text((90, y), l["description"][:40], fill=ink, font=f_body)
        draw.text((760, y), f"{l['quantity']:g}", fill=ink, font=f_body)
        draw.text((900, y), f"{currency} {l['line_total']:,.2f}", fill=ink, font=f_body)
        y += 40
    draw.line((90, y, W - 90, y), fill=ink, width=1); y += 25

    draw.text((760, y), "Subtotal:", fill=ink, font=f_body)
    draw.text((980, y), f"{currency} {subtotal:,.2f}", fill=ink, font=f_body); y += 40
    draw.text((760, y), "Tax:", fill=ink, font=f_body)
    draw.text((980, y), f"{currency} {tax_total:,.2f}", fill=ink, font=f_body); y += 40
    draw.line((760, y, W - 90, y), fill=ink, width=2); y += 15
    draw.text((760, y), "Grand Total:", fill=ink, font=f_head)
    draw.text((980, y), f"{currency} {grand_total:,.2f}", fill=ink, font=f_head); y += 60

    if bank_account:
        draw.text((90, y), f"Remit to: {bank_account}", fill=ink, font=f_small); y += 40
    if footer_note:
        y += 20
        draw.text((90, y), footer_note[:80], fill=ink, font=f_small)

    # Scan-realism: slight rotation and a bit of Gaussian noise.
    bg = bg.rotate(-1.3, fillcolor=(250, 247, 240), expand=False)
    rng = random.Random(0)   # deterministic noise so SHA256 is stable across regenerations
    pixels = bg.load()
    for _ in range(3500):
        px = rng.randrange(W)
        py = rng.randrange(H)
        r, g, b = pixels[px, py]
        n = rng.randrange(-25, 25)
        pixels[px, py] = (max(0, min(255, r + n)), max(0, min(255, g + n)), max(0, min(255, b + n)))

    # Embed as JPEG (mimics a real phone-scan pipeline). No text layer added.
    buf = _io.BytesIO()
    bg.save(buf, format="JPEG", quality=78)
    buf.seek(0)
    from reportlab.lib.utils import ImageReader
    img_reader = ImageReader(buf)

    c = pdfcanvas.Canvas(str(path), pagesize=A4)
    page_w, page_h = A4
    c.drawImage(img_reader, 0, 0, width=page_w, height=page_h)
    c.showPage()
    c.save()


LAYOUT_BUILDERS = {
    "default": _build_pdf,
    "minimalist": _build_pdf_minimalist,
    "letter": _build_pdf_letter,
    "scanned": _build_pdf_scanned,
}


def _fixture_to_pdf_and_cache(name: str, factory, vendor_master: dict) -> None:
    vendor, invoice, lines, meta = factory()
    # Default: use the master bank_account so the fixture matches (auto-approve).
    # If the fixture explicitly overrides, use that instead (e.g. BEC-attack case).
    if "bank_account_override" in meta:
        bank_account = meta["bank_account_override"]
    else:
        master_entry = vendor_master.get(vendor.get("tax_id") or "")
        bank_account = master_entry.get("bank_account") if master_entry else None

    layout_key = meta.get("layout", "default")
    build_fn = LAYOUT_BUILDERS[layout_key]

    pdf_path = INVOICES / name
    build_fn(
        pdf_path,
        vendor=vendor,
        invoice=invoice,
        lines=lines,
        subtotal=meta["subtotal"],
        tax_total=meta["tax_total"],
        grand_total=meta["grand_total"],
        po_ref=meta.get("po_ref"),
        currency=meta.get("currency", "INR"),
        footer_note=meta.get("footer_note"),
        bank_account=bank_account,
    )
    sha = _sha256(pdf_path)

    # Scanned-image fixtures produce a cache entry too — it represents what the
    # LLM vision endpoint would return. Keeping it cached makes the demo
    # deterministic and offline (no live vision call needed to demo the OCR path).
    source_quotes = {
        "invoice_date": invoice["date"],
        "grand_total": f"{meta['currency']} {meta['grand_total']:,.2f}",
        "subtotal": f"{meta['currency']} {meta['subtotal']:,.2f}",
        "tax_total": f"{meta['currency']} {meta['tax_total']:,.2f}",
        "vendor.name": vendor["display_name"],
    }
    if invoice.get("number"):
        source_quotes["invoice_number"] = invoice["number"]

    field_confidence = {
        "invoice_number": "HIGH",
        "invoice_date": "HIGH",
        "grand_total": "HIGH",
        "vendor.name": "HIGH",
    }
    # Fixture can force a downgraded confidence for a specific field (e.g. LOW-conf demo).
    field_confidence.update(meta.get("override_confidence", {}))

    entry = _cache_entry(
        invoice_number=invoice["number"],
        invoice_date=invoice["date"],
        vendor_name=vendor["display_name"],
        vendor_tax_id=vendor.get("tax_id"),
        vendor_bank_account=bank_account,
        currency=meta.get("currency", "INR"),
        po_references=[meta["po_ref"]] if meta.get("po_ref") else [],
        line_items=[dict(l, tax_amount=None) for l in lines],
        subtotal=meta["subtotal"],
        tax_total=meta["tax_total"],
        grand_total=meta["grand_total"],
        source_quotes=source_quotes,
        field_confidence=field_confidence,
    )
    (CACHE / f"{sha}.json").write_text(json.dumps(entry, indent=2))
    print(f"  {name:32s}  →  sha={sha[:12]}  layout={layout_key}  cached")


def generate_all() -> None:
    INVOICES.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    for old in list(INVOICES.glob("*.pdf")) + list(CACHE.glob("*.json")):
        old.unlink()
    vendor_master = _load_vendor_master()
    print(f"Generating {len(FIXTURES)} fixtures...")
    for name, factory in FIXTURES:
        _fixture_to_pdf_and_cache(name, factory, vendor_master)
    print(f"Done. PDFs → {INVOICES}, cache → {CACHE}")


if __name__ == "__main__":
    generate_all()
