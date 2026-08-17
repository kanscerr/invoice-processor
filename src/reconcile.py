"""R1-R9 business rule checks. Every function is a pure function of its inputs."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Optional

from rapidfuzz.distance import Levenshtein

from .schemas import (
    NormalizedInvoice, PurchaseOrder, CheckResult, LineItemMatch, Vendor,
)
from .config import load_config, load_vendors
from .normalize import normalize_invoice_number, normalize_text_for_match
from .retrieve import RetrievalResult


def _today() -> date:
    """Wrapped so tests can monkeypatch."""
    return datetime.now().date()


def _normalize_account(s: Optional[str]) -> str:
    """Strip whitespace, punctuation, and case for bank account comparisons."""
    if not s:
        return ""
    return "".join(ch for ch in s.upper() if ch.isalnum())


REQUIRED_FIELDS = ["invoice_number", "invoice_date", "vendor.name", "grand_total", "currency"]


# ---------- R1: Vendor ----------

def check_vendor(invoice: NormalizedInvoice) -> CheckResult:
    vendors = load_vendors()
    cfg = load_config()["vendor"]

    method = invoice.vendor_match_method
    score = invoice.vendor_fuzzy_score
    vendor_obj = None
    if invoice.vendor_id:
        vendor_obj = next((v for v in vendors if v.vendor_id == invoice.vendor_id), None)

    if method == "none" or vendor_obj is None:
        return CheckResult(
            name="vendor",
            result="FAIL",
            reason=f"No approved vendor matched extracted name \"{invoice.vendor.name}\".",
            evidence={
                "extracted_name": invoice.vendor.name,
                "best_fuzzy_score": round(score, 3) if score else None,
                "threshold": cfg["fuzzy_warn"],
            },
            reject_worthy=True,
        )

    if not vendor_obj.approved:
        return CheckResult(
            name="vendor",
            result="WARN",
            reason=f"Matched vendor {vendor_obj.canonical_name} is not on the approved list.",
            evidence={"vendor_id": vendor_obj.vendor_id, "approved": False, "match_method": method},
        )

    if method == "fuzzy" and score is not None and score < cfg["fuzzy_pass"]:
        return CheckResult(
            name="vendor",
            result="WARN",
            reason=(
                f"Vendor \"{invoice.vendor.name}\" matched {vendor_obj.canonical_name} "
                f"by fuzzy score {score:.2f} — below auto-approve threshold {cfg['fuzzy_pass']:.2f}."
            ),
            evidence={
                "extracted_name": invoice.vendor.name,
                "matched_canonical": vendor_obj.canonical_name,
                "fuzzy_score": round(score, 3),
                "match_method": method,
            },
        )

    # Tax-ID cross-check. If we matched the vendor by NAME (not by tax_id),
    # and both parties have a tax_id, they must agree. A mismatch is a
    # fraud/data-integrity signal — route to review, don't hard-reject
    # (tax_id changes are legitimate for mergers, GST re-registration, etc.).
    if method != "tax_id":
        inv_tax_id = (invoice.vendor.tax_id or "").strip().upper()
        master_tax_id = (vendor_obj.tax_id or "").strip().upper()
        if inv_tax_id and master_tax_id and inv_tax_id != master_tax_id:
            return CheckResult(
                name="vendor",
                result="WARN",
                reason=(
                    f"Vendor name matched {vendor_obj.canonical_name}, but the tax ID on the "
                    f"invoice ({invoice.vendor.tax_id}) does not match the tax ID on record "
                    f"({vendor_obj.tax_id}). Possible spoofing or an unrecorded tax-ID change."
                ),
                evidence={
                    "vendor_id": vendor_obj.vendor_id,
                    "canonical_name": vendor_obj.canonical_name,
                    "match_method": method,
                    "invoice_tax_id": invoice.vendor.tax_id,
                    "master_tax_id": vendor_obj.tax_id,
                },
            )

    return CheckResult(
        name="vendor",
        result="PASS",
        reason=f"Matched approved vendor {vendor_obj.canonical_name} ({method}).",
        evidence={
            "vendor_id": vendor_obj.vendor_id,
            "canonical_name": vendor_obj.canonical_name,
            "match_method": method,
            "fuzzy_score": round(score, 3) if score else None,
            "tax_id_verified": bool((invoice.vendor.tax_id or "").strip() and (vendor_obj.tax_id or "").strip()),
        },
    )


# ---------- R2: PO ----------

def check_po(invoice: NormalizedInvoice, retrieval: RetrievalResult, po: Optional[PurchaseOrder]) -> CheckResult:
    if retrieval.match_type == "exact_ref" and po is not None:
        if po.status == "OPEN":
            return CheckResult(
                name="po", result="PASS",
                reason=f"Invoice references {po.po_number} which is OPEN.",
                evidence={"po_number": po.po_number, "status": po.status, "match_type": retrieval.match_type},
            )
        return CheckResult(
            name="po", result="WARN",
            reason=f"Invoice references {po.po_number} but the PO status is {po.status}.",
            evidence={"po_number": po.po_number, "status": po.status},
        )
    if retrieval.match_type == "score_dominated" and po is not None:
        return CheckResult(
            name="po", result="PASS",
            reason=retrieval.reason,
            evidence={
                "po_number": po.po_number,
                "candidates": [c.model_dump() for c in retrieval.candidates],
                "match_type": retrieval.match_type,
            },
        )
    if retrieval.match_type == "inferred_single" and po is not None:
        return CheckResult(
            name="po", result="WARN",
            reason=(
                f"No PO reference on the invoice; inferred {po.po_number} by vendor + amount + date. "
                f"Recommended: human confirmation."
            ),
            evidence={"po_number": po.po_number, "match_type": retrieval.match_type},
        )
    if retrieval.match_type == "ambiguous":
        return CheckResult(
            name="po", result="WARN",
            reason=retrieval.reason,
            evidence={
                "candidates": [c.model_dump() for c in retrieval.candidates],
                "match_type": retrieval.match_type,
            },
        )
    return CheckResult(
        name="po", result="WARN",
        reason=retrieval.reason,
        evidence={"match_type": retrieval.match_type, "po_references": invoice.po_references},
    )


# ---------- R3: Currency ----------

def check_currency(invoice: NormalizedInvoice, po: Optional[PurchaseOrder]) -> CheckResult:
    if po is None:
        return CheckResult(
            name="currency", result="PASS",
            reason="No matched PO available — currency check skipped.",
            evidence={"invoice_currency": invoice.currency},
        )
    if invoice.currency == po.currency:
        return CheckResult(
            name="currency", result="PASS",
            reason=f"Invoice currency {invoice.currency} matches PO {po.po_number}.",
            evidence={"invoice_currency": invoice.currency, "po_currency": po.currency},
        )
    return CheckResult(
        name="currency", result="WARN",
        reason=(
            f"Invoice currency {invoice.currency} does not match PO currency {po.currency}. "
            f"FX conversion required — routing to review."
        ),
        evidence={"invoice_currency": invoice.currency, "po_currency": po.currency},
    )


# ---------- R4: Amount ----------

def check_amount(invoice: NormalizedInvoice, po: Optional[PurchaseOrder]) -> CheckResult:
    cfg = load_config()["tolerance"]

    self_diff = abs(invoice.subtotal + invoice.tax_total - invoice.grand_total)
    if self_diff > cfg["self_consistency_rupees"]:
        return CheckResult(
            name="amount", result="WARN",
            reason=(
                f"Invoice arithmetic does not tie: subtotal ({invoice.subtotal}) + tax ({invoice.tax_total}) "
                f"= {invoice.subtotal + invoice.tax_total}, but grand_total = {invoice.grand_total}."
            ),
            evidence={
                "subtotal": invoice.subtotal, "tax_total": invoice.tax_total,
                "grand_total": invoice.grand_total, "self_diff": round(self_diff, 2),
            },
        )

    if po is None:
        return CheckResult(
            name="amount", result="PASS",
            reason="Invoice internal arithmetic ties. No matched PO to compare against.",
            evidence={"grand_total": invoice.grand_total},
        )

    previously_invoiced = po.po_amount - po.remaining_amount
    new_cumulative = previously_invoiced + invoice.grand_total
    tolerance = min(cfg["amount_pct"] * po.po_amount, cfg["amount_abs"])
    hard_limit = po.po_amount * (1 + cfg["amount_hard_pct"])

    ev = {
        "invoice_total": invoice.grand_total,
        "po_amount": po.po_amount,
        "po_remaining": po.remaining_amount,
        "previously_invoiced": round(previously_invoiced, 2),
        "cumulative_after_this": round(new_cumulative, 2),
        "tolerance": round(tolerance, 2),
    }

    if new_cumulative <= po.po_amount + tolerance:
        return CheckResult(
            name="amount", result="PASS",
            reason=(
                f"Invoice total ₹{invoice.grand_total:,.0f} keeps cumulative usage of PO {po.po_number} "
                f"at ₹{new_cumulative:,.0f} against a limit of ₹{po.po_amount:,.0f} (+₹{tolerance:,.0f} tolerance)."
            ),
            evidence=ev,
        )
    if new_cumulative <= hard_limit:
        return CheckResult(
            name="amount", result="WARN",
            reason=(
                f"Cumulative PO usage would reach ₹{new_cumulative:,.0f} vs PO ₹{po.po_amount:,.0f} — "
                f"outside standard tolerance but within {cfg['amount_hard_pct']*100:.0f}%."
            ),
            evidence=ev,
        )
    return CheckResult(
        name="amount", result="WARN",
        reason=(
            f"Cumulative PO usage would reach ₹{new_cumulative:,.0f}, exceeding PO ₹{po.po_amount:,.0f} by "
            f"more than {cfg['amount_hard_pct']*100:.0f}%. Likely PO amendment or change order required."
        ),
        evidence=ev,
    )


# ---------- R5: Duplicate ----------

def check_duplicate(invoice: NormalizedInvoice, prior_invoices: list[dict]) -> CheckResult:
    cfg = load_config()["duplicate"]
    window = timedelta(days=cfg["window_days"])
    try:
        idate = date.fromisoformat(invoice.invoice_date)
    except (ValueError, TypeError):
        idate = None

    inv_num_norm = normalize_invoice_number(invoice.invoice_number)
    inv_vendor_norm = normalize_text_for_match(invoice.vendor.name)
    inv_amt = round(invoice.grand_total, 2)

    within_window: list[dict] = []
    for prior in prior_invoices:
        try:
            approved_dt = datetime.fromisoformat(prior["approved_at"]).date()
        except (KeyError, ValueError):
            continue
        if idate and (approved_dt < idate - window):
            continue
        within_window.append(prior)

    for prior in within_window:
        p_num = normalize_invoice_number(prior.get("invoice_number", ""))
        p_vendor = normalize_text_for_match(prior.get("vendor_name", ""))
        p_amt = round(float(prior.get("grand_total", 0)), 2)
        p_date = prior.get("invoice_date", "")
        if (p_num == inv_num_norm and p_vendor == inv_vendor_norm
                and p_amt == inv_amt and p_date == invoice.invoice_date):
            return CheckResult(
                name="duplicate", result="FAIL",
                reason=(
                    f"Exact duplicate of a previously approved invoice ({prior.get('invoice_number')} "
                    f"from {prior.get('vendor_name')}, run {prior.get('run_id')})."
                ),
                evidence={"prior_run_id": prior.get("run_id"), "match_type": "exact"},
                reject_worthy=True,
            )

    for prior in within_window:
        p_num_raw = prior.get("invoice_number", "")
        p_num = normalize_invoice_number(p_num_raw)
        p_vendor = normalize_text_for_match(prior.get("vendor_name", ""))
        p_amt = round(float(prior.get("grand_total", 0)), 2)
        if p_vendor == inv_vendor_norm and p_amt == inv_amt:
            lev = Levenshtein.distance(inv_num_norm, p_num)
            if 0 < lev <= cfg["invoice_number_lev_threshold"]:
                return CheckResult(
                    name="duplicate", result="WARN",
                    reason=(
                        f"Near-duplicate of previously approved invoice {p_num_raw}: same vendor and "
                        f"same amount, invoice number differs by {lev} character."
                    ),
                    evidence={
                        "prior_run_id": prior.get("run_id"),
                        "prior_invoice_number": p_num_raw,
                        "this_invoice_number": invoice.invoice_number,
                        "levenshtein": lev,
                        "match_type": "near_dup_invnum",
                    },
                )

    for prior in within_window:
        p_vendor = normalize_text_for_match(prior.get("vendor_name", ""))
        p_amt = round(float(prior.get("grand_total", 0)), 2)
        p_date = prior.get("invoice_date", "")
        p_num = normalize_invoice_number(prior.get("invoice_number", ""))
        if (p_vendor == inv_vendor_norm and p_amt == inv_amt and p_date == invoice.invoice_date
                and p_num != inv_num_norm):
            return CheckResult(
                name="duplicate", result="WARN",
                reason=(
                    "Same vendor, amount, and date as a previously approved invoice, but with a "
                    "different invoice number. Possible resubmission."
                ),
                evidence={"prior_run_id": prior.get("run_id"), "match_type": "near_dup_vad"},
            )

    return CheckResult(
        name="duplicate", result="PASS",
        reason="No prior invoice matches within the duplicate detection window.",
        evidence={"window_days": cfg["window_days"], "prior_records_checked": len(within_window)},
    )


# ---------- R6: Line items ----------

def check_line_items(invoice: NormalizedInvoice, po: Optional[PurchaseOrder], matches: list[LineItemMatch]) -> CheckResult:
    if po is None:
        return CheckResult(
            name="line_items", result="PASS",
            reason="No matched PO — line-item reconciliation skipped.",
            evidence={},
        )
    if not invoice.line_items:
        return CheckResult(
            name="line_items", result="PASS",
            reason="Invoice has no itemised lines — nothing to reconcile.",
            evidence={},
        )
    if not matches:
        return CheckResult(
            name="line_items", result="WARN",
            reason="Line-item reconciliation did not run.",
            evidence={},
        )

    unmatched = [m for m in matches if m.method == "unmatched" or m.po_line_id is None]
    matched = [m for m in matches if m.po_line_id is not None]

    qty_exceeded: list[dict] = []
    po_lookup = {li.line_id: li for li in po.line_items}
    for m in matched:
        po_line = po_lookup.get(m.po_line_id)
        if not po_line:
            continue
        this_qty = invoice.line_items[m.invoice_line_index].quantity
        cumulative = po_line.quantity_invoiced + this_qty
        if cumulative > po_line.quantity_ordered + 0.001:
            qty_exceeded.append({
                "invoice_line_index": m.invoice_line_index,
                "invoice_description": m.invoice_description,
                "po_line_id": m.po_line_id,
                "qty_ordered": po_line.quantity_ordered,
                "qty_invoiced_before": po_line.quantity_invoiced,
                "qty_this_invoice": this_qty,
                "cumulative": round(cumulative, 3),
            })

    ev = {
        "total_invoice_lines": len(invoice.line_items),
        "matched": [{"idx": m.invoice_line_index, "po_line_id": m.po_line_id, "method": m.method} for m in matched],
        "unmatched": [{"idx": m.invoice_line_index, "description": m.invoice_description} for m in unmatched],
        "qty_exceeded": qty_exceeded,
    }

    if unmatched and qty_exceeded:
        return CheckResult(
            name="line_items", result="WARN",
            reason=(
                f"{len(unmatched)} of {len(invoice.line_items)} invoice line(s) did not match any PO "
                f"line, and {len(qty_exceeded)} matched line(s) exceed the ordered quantity."
            ),
            evidence=ev,
        )
    if unmatched:
        first = unmatched[0]
        return CheckResult(
            name="line_items", result="WARN",
            reason=(
                f"{len(unmatched)} of {len(invoice.line_items)} invoice line(s) did not match any PO line. "
                f"First unmatched: \"{first.invoice_description}\"."
            ),
            evidence=ev,
        )
    if qty_exceeded:
        return CheckResult(
            name="line_items", result="WARN",
            reason=f"{len(qty_exceeded)} invoice line(s) would exceed the PO's ordered quantity.",
            evidence=ev,
        )
    return CheckResult(
        name="line_items", result="PASS",
        reason=f"All {len(matched)} invoice line(s) reconcile against PO {po.po_number}.",
        evidence=ev,
    )


# ---------- R7: Required fields ----------

def check_required_fields(invoice: NormalizedInvoice) -> CheckResult:
    missing: list[str] = []
    low_confidence: list[str] = []

    if not invoice.invoice_number: missing.append("invoice_number")
    if not invoice.invoice_date: missing.append("invoice_date")
    if not invoice.vendor.name: missing.append("vendor.name")
    if invoice.grand_total is None: missing.append("grand_total")
    if not invoice.currency: missing.append("currency")

    for field in REQUIRED_FIELDS:
        conf = invoice.field_confidence.get(field)
        if conf == "LOW":
            low_confidence.append(field)

    if missing:
        return CheckResult(
            name="required_fields", result="WARN",
            reason=f"Missing required field(s): {', '.join(missing)}.",
            evidence={"missing": missing, "low_confidence": low_confidence},
        )
    if low_confidence:
        return CheckResult(
            name="required_fields", result="WARN",
            reason=f"Required field(s) extracted with LOW confidence: {', '.join(low_confidence)}.",
            evidence={"low_confidence": low_confidence},
        )
    return CheckResult(
        name="required_fields", result="PASS",
        reason="All required fields present at HIGH or MEDIUM confidence.",
        evidence={},
    )


# ---------- R8: Dates ----------

def check_dates(invoice: NormalizedInvoice, po: Optional[PurchaseOrder]) -> CheckResult:
    po_cfg = load_config()["po"]
    sanity = load_config()["date_sanity"]

    try:
        idate = date.fromisoformat(invoice.invoice_date)
    except (ValueError, TypeError):
        return CheckResult(
            name="dates", result="WARN",
            reason=f"Invoice date {invoice.invoice_date} could not be parsed.",
            evidence={"invoice_date": invoice.invoice_date},
        )

    today = _today()
    future_limit = today + timedelta(days=sanity["future_days_max"])
    past_limit = today - timedelta(days=sanity["past_days_max"])

    if idate > future_limit:
        days = (idate - today).days
        return CheckResult(
            name="dates", result="WARN",
            reason=(
                f"Invoice date {invoice.invoice_date} is {days} days in the future — "
                f"beyond the {sanity['future_days_max']}-day forward tolerance. Possible date error or fraud."
            ),
            evidence={"invoice_date": invoice.invoice_date, "today": today.isoformat(), "days_ahead": days},
        )
    if idate < past_limit:
        days = (today - idate).days
        return CheckResult(
            name="dates", result="WARN",
            reason=(
                f"Invoice date {invoice.invoice_date} is {days} days old — beyond the "
                f"{sanity['past_days_max']}-day backward tolerance. Requires special approval."
            ),
            evidence={"invoice_date": invoice.invoice_date, "today": today.isoformat(), "days_old": days},
        )

    if po is None:
        return CheckResult(
            name="dates", result="PASS",
            reason=f"Invoice date {invoice.invoice_date} passes sanity checks. No PO to window-check against.",
            evidence={"invoice_date": invoice.invoice_date, "today": today.isoformat()},
        )
    try:
        vf = date.fromisoformat(po.valid_from)
        vu = date.fromisoformat(po.valid_until)
    except (ValueError, TypeError):
        return CheckResult(
            name="dates", result="WARN",
            reason="PO date could not be parsed.",
            evidence={"valid_from": po.valid_from, "valid_until": po.valid_until},
        )
    lo = vf - timedelta(days=po_cfg["date_buffer_before_days"])
    hi = vu + timedelta(days=po_cfg["date_buffer_after_days"])
    if lo <= idate <= hi:
        return CheckResult(
            name="dates", result="PASS",
            reason=(
                f"Invoice date {invoice.invoice_date} falls within PO validity window "
                f"[{lo.isoformat()}, {hi.isoformat()}] and passes sanity checks."
            ),
            evidence={"invoice_date": invoice.invoice_date, "lower": lo.isoformat(), "upper": hi.isoformat()},
        )
    return CheckResult(
        name="dates", result="WARN",
        reason=(
            f"Invoice date {invoice.invoice_date} is outside the PO validity window "
            f"[{lo.isoformat()}, {hi.isoformat()}] including standard billing-lag buffer."
        ),
        evidence={"invoice_date": invoice.invoice_date, "lower": lo.isoformat(), "upper": hi.isoformat()},
    )


# ---------- R10: Payment instructions (bank account) ----------

def check_payment_instructions(invoice: NormalizedInvoice) -> CheckResult:
    """Cross-check the bank account on the invoice against the vendor master.

    A mismatch is one of the strongest indicators of Business Email Compromise
    (BEC) — attacker sends a real-looking invoice with a substituted bank
    account. Never auto-reject (legitimate account changes happen), always
    route to human review.
    """
    if not invoice.vendor_id:
        return CheckResult(
            name="payment_instructions", result="PASS",
            reason="No resolved vendor — payment-instruction cross-check skipped.",
            evidence={},
        )
    vendors = load_vendors()
    vendor_obj = next((v for v in vendors if v.vendor_id == invoice.vendor_id), None)
    if not vendor_obj:
        return CheckResult(
            name="payment_instructions", result="PASS",
            reason="Vendor not found in master — cross-check skipped.",
            evidence={},
        )

    inv_bank = _normalize_account(invoice.vendor.bank_account)
    master_bank = _normalize_account(vendor_obj.bank_account)

    if not inv_bank or not master_bank:
        return CheckResult(
            name="payment_instructions", result="PASS",
            reason=(
                "Payment instructions absent from invoice or master — cross-check "
                "skipped. Consider requiring bank details on every invoice."
            ),
            evidence={
                "invoice_has_bank_account": bool(inv_bank),
                "master_has_bank_account": bool(master_bank),
            },
        )

    if inv_bank != master_bank:
        return CheckResult(
            name="payment_instructions", result="WARN",
            reason=(
                f"Bank account on the invoice does not match the vendor master. "
                f"Classic Business Email Compromise (BEC) indicator — confirm with the "
                f"vendor via a verified channel BEFORE paying."
            ),
            evidence={
                "invoice_bank_account": invoice.vendor.bank_account,
                "master_bank_account": vendor_obj.bank_account,
            },
        )

    return CheckResult(
        name="payment_instructions", result="PASS",
        reason=f"Invoice bank account matches vendor master for {vendor_obj.canonical_name}.",
        evidence={"bank_account_verified": True},
    )


# ---------- R9: Tax ----------

def check_tax(invoice: NormalizedInvoice) -> CheckResult:
    cfg = load_config()["tax"]
    if invoice.subtotal <= 0:
        return CheckResult(
            name="tax", result="WARN",
            reason="Subtotal is zero or negative — cannot compute implied tax rate.",
            evidence={"subtotal": invoice.subtotal, "tax_total": invoice.tax_total},
        )
    implied = invoice.tax_total / invoice.subtotal
    if cfg["min_implied_rate"] <= implied <= cfg["max_implied_rate"]:
        return CheckResult(
            name="tax", result="PASS",
            reason=f"Implied tax rate {implied*100:.1f}% is within [{cfg['min_implied_rate']*100:.0f}%, {cfg['max_implied_rate']*100:.0f}%].",
            evidence={"implied_rate": round(implied, 4), "tax_total": invoice.tax_total, "subtotal": invoice.subtotal},
        )
    return CheckResult(
        name="tax", result="WARN",
        reason=f"Implied tax rate {implied*100:.1f}% is outside the sane range [{cfg['min_implied_rate']*100:.0f}%, {cfg['max_implied_rate']*100:.0f}%].",
        evidence={"implied_rate": round(implied, 4), "tax_total": invoice.tax_total, "subtotal": invoice.subtotal},
    )


# ---------- Orchestrator ----------

def run_all_checks(
    invoice: NormalizedInvoice,
    retrieval: RetrievalResult,
    po: Optional[PurchaseOrder],
    line_matches: list[LineItemMatch],
    prior_invoices: list[dict],
) -> dict[str, CheckResult]:
    return {
        "vendor": check_vendor(invoice),
        "po": check_po(invoice, retrieval, po),
        "currency": check_currency(invoice, po),
        "amount": check_amount(invoice, po),
        "duplicate": check_duplicate(invoice, prior_invoices),
        "line_items": check_line_items(invoice, po, line_matches),
        "required_fields": check_required_fields(invoice),
        "dates": check_dates(invoice, po),
        "tax": check_tax(invoice),
        "payment_instructions": check_payment_instructions(invoice),
    }
