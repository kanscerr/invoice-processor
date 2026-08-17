"""Deterministic normalisation: dates, amounts, vendor lookup."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from rapidfuzz import fuzz

from .schemas import NormalizedInvoice, ExtractedInvoice, Vendor
from .config import load_vendors, load_config


DATE_FORMATS = [
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d-%b-%Y",
    "%d-%B-%Y",
]


def parse_date(s: str) -> Optional[str]:
    """Return ISO date string, or None if unparseable."""
    if not s:
        return None
    s = s.strip()
    # Already ISO?
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            date.fromisoformat(s)
            return s
        except ValueError:
            return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def normalize_text_for_match(s: str) -> str:
    """Lowercase, strip, collapse whitespace, drop punctuation for name comparisons."""
    s = s.lower().strip()
    s = re.sub(r"[.,;:!\"'()\[\]{}/\\]", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s


def normalize_invoice_number(s: str) -> str:
    """Uppercase, strip whitespace and punctuation for R5 dedup key."""
    return re.sub(r"[\s\-_./]", "", s.upper())


def resolve_vendor(name: str, tax_id: Optional[str] = None) -> tuple[Optional[Vendor], str, Optional[float]]:
    """Resolve an extracted vendor name to a vendor record.

    Returns (vendor_or_None, match_method, fuzzy_score_or_None).
    match_method is one of: "tax_id", "exact", "alias_exact", "fuzzy", "none".
    """
    vendors = load_vendors()
    cfg = load_config()["vendor"]

    if tax_id:
        for v in vendors:
            if v.tax_id and v.tax_id.strip().upper() == tax_id.strip().upper():
                return v, "tax_id", None

    name_norm = normalize_text_for_match(name)

    for v in vendors:
        if normalize_text_for_match(v.canonical_name) == name_norm:
            return v, "exact", None

    for v in vendors:
        for alias in v.aliases:
            if normalize_text_for_match(alias) == name_norm:
                return v, "alias_exact", None

    best_score = 0.0
    best_vendor: Optional[Vendor] = None
    for v in vendors:
        candidates = [v.canonical_name] + list(v.aliases)
        for c in candidates:
            score = fuzz.token_sort_ratio(name_norm, normalize_text_for_match(c)) / 100.0
            if score > best_score:
                best_score = score
                best_vendor = v

    if best_score >= cfg["fuzzy_pass"] or best_score >= cfg["fuzzy_warn"]:
        return best_vendor, "fuzzy", best_score

    return None, "none", best_score


def normalize_invoice(extracted: ExtractedInvoice) -> NormalizedInvoice:
    """Apply date and vendor normalisation. Returns a new NormalizedInvoice."""
    data = extracted.model_dump()

    iso = parse_date(data["invoice_date"])
    if iso:
        data["invoice_date"] = iso
    if data.get("due_date"):
        iso_due = parse_date(data["due_date"])
        if iso_due:
            data["due_date"] = iso_due

    vendor_obj, method, score = resolve_vendor(
        data["vendor"]["name"], data["vendor"].get("tax_id")
    )
    normalised = NormalizedInvoice(**data)
    if vendor_obj:
        normalised.vendor_id = vendor_obj.vendor_id
    normalised.vendor_match_method = method
    normalised.vendor_fuzzy_score = score
    return normalised
