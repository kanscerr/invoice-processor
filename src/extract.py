"""LLM-based invoice extraction with cache-first behaviour and source-quote validation.

Cache lookup uses the file's SHA256 as key: `tests/fixtures/extracted_cache/<sha>.json`.
The cache makes the demo runnable without an API key and end-to-end tests deterministic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from .schemas import ExtractedInvoice
from .config import EXTRACTED_CACHE_DIR, load_config, resolve_model
from .llm import call_json, call_json_vision, LLMUnavailable


SYSTEM_PROMPT = (
    "You extract structured data from vendor invoices. "
    "Return ONLY valid JSON matching the schema described. "
    "For every numeric field (grand_total, subtotal, tax_total, line item amounts) "
    "you MUST include the exact text quote from the invoice that contains that value "
    "in the `source_quotes` map, keyed by field name. "
    "Bank account / payment instructions are FRAUD-CRITICAL — never omit them if they "
    "appear anywhere on the invoice."
)


EXTRACT_PROMPT_TEMPLATE = """Extract this invoice into the following JSON schema. Every listed
field must appear in your output — use null (or an empty string / empty list for
strings and arrays) when the invoice truly does not contain that data. Do NOT
omit fields.

{{
  "invoice_number": "string (or empty string if absent)",
  "invoice_date": "string, prefer ISO YYYY-MM-DD if visible",
  "due_date": "string or null",
  "vendor": {{
    "name": "string — vendor's business name as printed",
    "tax_id": "string or null — GSTIN / PAN / VAT / EIN / any tax registration number",
    "address": "string or null",
    "bank_account": "string or null — payment instructions the vendor prints on the invoice: bank code, IFSC/SWIFT/routing, account number, IBAN, UPI ID, or any 'Remit to' / 'Wire to' / 'Bank details' line. CAPTURE THIS WHENEVER IT APPEARS — it is the primary field used to detect Business Email Compromise (BEC) fraud. Combine multiple fields into a single string, e.g. 'HDFC0001234 / 50100234567890' or 'IBAN GB29 NWBK 6016 1331 9268 19'."
  }},
  "currency": "ISO 4217 code (INR, USD, EUR, GBP, ...) inferred from currency symbol or explicit label. Default INR if unclear.",
  "po_references": ["string", ...],
  "line_items": [
    {{"description": "string", "quantity": number, "unit_price": number, "line_total": number, "tax_amount": number or null}}
  ],
  "subtotal": number,
  "tax_total": number,
  "grand_total": number,
  "payment_terms": "string or null — e.g. 'Net 30', 'Due on receipt', 'Due immediately'",
  "source_quotes": {{
    "invoice_number": "exact quoted text from invoice",
    "invoice_date": "exact quoted text",
    "grand_total": "exact quoted text (with currency symbol / label)",
    "subtotal": "exact quoted text",
    "tax_total": "exact quoted text",
    "vendor.bank_account": "exact quoted text if bank details were present"
  }},
  "field_confidence": {{
    "invoice_number": "HIGH|MEDIUM|LOW",
    "invoice_date": "HIGH|MEDIUM|LOW",
    "grand_total": "HIGH|MEDIUM|LOW",
    "vendor.name": "HIGH|MEDIUM|LOW",
    "vendor.bank_account": "HIGH|MEDIUM|LOW (only when a value was extracted)"
  }}
}}

Rules:
- For every numeric field, `source_quotes` must contain the actual text as it appears
  in the invoice (with the currency symbol / label).
- Set confidence to LOW if you had to infer a value rather than read it directly
  (e.g., you computed subtotal from line items because it wasn't printed).
- Bank account details MUST be captured when visible. Look for keywords like
  "Bank", "Account", "IFSC", "SWIFT", "IBAN", "Routing", "Remit to", "Wire to",
  "UPI", "Payment instructions", "For payment".

Invoice text:
---
{text}
---

Return ONLY the JSON object.
"""


def _cache_path(sha256: str) -> Path:
    return EXTRACTED_CACHE_DIR / f"{sha256}.json"


def load_cached_extraction(sha256: str) -> Optional[ExtractedInvoice]:
    p = _cache_path(sha256)
    if not p.exists():
        return None
    try:
        return ExtractedInvoice(**json.loads(p.read_text()))
    except (json.JSONDecodeError, ValidationError):
        return None


def save_cached_extraction(sha256: str, invoice: ExtractedInvoice) -> None:
    EXTRACTED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_path(sha256).write_text(invoice.model_dump_json(indent=2))


def _normalise_for_quote(s: str) -> str:
    """Whitespace and case-collapsed form for source-quote presence checks."""
    return " ".join(s.split()).lower()


def validate_source_quotes(invoice: ExtractedInvoice, text: str) -> ExtractedInvoice:
    """Downgrade confidence to LOW for any field whose source_quote is not in the text.

    This is the anti-hallucination guard: if the model claims a value came from a
    specific string, that string must actually be on the page.
    """
    norm_text = _normalise_for_quote(text)
    for field, quote in list(invoice.source_quotes.items()):
        if not quote:
            continue
        if _normalise_for_quote(quote) not in norm_text:
            invoice.field_confidence[field] = "LOW"
    return invoice


def extract_invoice(text: str, sha256: str, *, use_cache: bool = True) -> ExtractedInvoice:
    """Extract structured invoice data.

    Two modes controlled by `use_cache`:

    - **use_cache=True** (CLI / tests / deterministic reruns):
        Cache first. If a cached extraction exists, use it. If not, call the LLM
        and populate the cache. Cache MISS + no API key → LLMUnavailable.

    - **use_cache=False** (web uploads / interactive demo):
        LLM first. Always call the model so the reviewer sees real extraction
        happening. If the LLM is unavailable (no API key, provider down), fall
        back to any cached extraction as a safety net so the demo still works
        offline. If neither succeeds, raise LLMUnavailable — caller routes to
        REVIEW with a specific reason.
    """
    if use_cache:
        cached = load_cached_extraction(sha256)
        if cached is not None:
            return validate_source_quotes(cached, text)

    cfg = load_config()["llm"]
    prompt = EXTRACT_PROMPT_TEMPLATE.format(text=text)
    try:
        raw = call_json(
            model=resolve_model("extract"),
            prompt=prompt,
            system=SYSTEM_PROMPT,
            temperature=cfg["temperature"],
            max_retries=cfg["max_retries"],
            max_tokens=4096,
        )
    except LLMUnavailable:
        # LLM-first mode: try the cache as a graceful safety net so the demo
        # still works when no API key is exported.
        if not use_cache:
            cached = load_cached_extraction(sha256)
            if cached is not None:
                return validate_source_quotes(cached, text)
        raise
    invoice = ExtractedInvoice(**raw)
    invoice = validate_source_quotes(invoice, text)
    save_cached_extraction(sha256, invoice)
    return invoice


# ---------- Vision (OCR) path ----------

VISION_TEXT_PLACEHOLDER = (
    "[This invoice is provided as one or more attached page images (rasterised scan). "
    "Read the fields directly from the images. Populate source_quotes with the exact "
    "text as it appears on the page — bank account, invoice number, dates, and totals "
    "must all be captured if visible.]"
)


def _rasterise_pdf_to_jpegs(pdf_path: Path, *, dpi: int = 200, max_edge_px: int = 1500) -> list[bytes]:
    """Render each PDF page to a JPEG-encoded byte string.

    DPI is capped at 200 to keep memory reasonable (a full-page A4 at 300 DPI is
    ~25 MB in RGB). The image is downscaled to `max_edge_px` on its longest side
    before JPEG encoding — enough resolution for the model to read numbers, small
    enough to stay well under provider size limits (Anthropic ~5 MB base64,
    OpenAI 20 MB per image).
    """
    import io
    import pdfplumber
    from PIL import Image

    jpegs: list[bytes] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            pil_img = page.to_image(resolution=dpi).original
            w, h = pil_img.size
            longest = max(w, h)
            if longest > max_edge_px:
                scale = max_edge_px / longest
                pil_img = pil_img.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.LANCZOS,
                )
            buf = io.BytesIO()
            pil_img.convert("RGB").save(buf, format="JPEG", quality=85)
            jpegs.append(buf.getvalue())
    return jpegs


def extract_invoice_from_images(pdf_path: Path, sha256: str, *, use_cache: bool = True) -> ExtractedInvoice:
    """Vision-based extraction — for scanned/image-only PDFs.

    Same two modes as `extract_invoice`:
    - use_cache=True: cache first, LLM vision fallback.
    - use_cache=False: LLM vision first, cache as graceful fallback when the
      provider is unavailable.
    """
    if use_cache:
        cached = load_cached_extraction(sha256)
        if cached is not None:
            return cached

    cfg = load_config()["llm"]
    try:
        images = _rasterise_pdf_to_jpegs(pdf_path)
        if not images:
            raise ValueError(f"pdfplumber produced no pages from {pdf_path.name}")

        prompt = EXTRACT_PROMPT_TEMPLATE.format(text=VISION_TEXT_PLACEHOLDER)
        raw = call_json_vision(
            model=resolve_model("vision"),
            prompt=prompt,
            images=images,
            system=SYSTEM_PROMPT,
            temperature=cfg["temperature"],
            max_retries=cfg["max_retries"],
            max_tokens=4096,
        )
    except LLMUnavailable:
        if not use_cache:
            cached = load_cached_extraction(sha256)
            if cached is not None:
                return cached
        raise
    invoice = ExtractedInvoice(**raw)
    # Note: no validate_source_quotes here — the raw OCR text isn't available to
    # verify against. We trust the model's own confidence self-assessment; R7
    # will still catch LOW-confidence required fields.
    save_cached_extraction(sha256, invoice)
    return invoice
