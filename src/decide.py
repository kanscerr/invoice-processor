"""Deterministic decision policy: a pure function over the check results."""

from __future__ import annotations

from .schemas import CheckResult, Decision


CHECK_ORDER = [
    "duplicate",              # earliest — reject-worthy potential
    "vendor",                 # reject-worthy potential
    "payment_instructions",   # fraud-critical: bank account mismatch surfaces near the top
    "po",
    "amount",
    "line_items",
    "currency",
    "dates",
    "required_fields",
    "tax",
]


def _sorted_checks(checks: dict[str, CheckResult]) -> list[CheckResult]:
    order = {n: i for i, n in enumerate(CHECK_ORDER)}
    return sorted(checks.values(), key=lambda c: order.get(c.name, len(order)))


def decide(checks: dict[str, CheckResult]) -> tuple[Decision, list[str], str]:
    """Return (decision, ordered reasons, recommended action)."""
    ordered = _sorted_checks(checks)
    reject_worthy = [c for c in ordered if c.result == "FAIL" and c.reject_worthy]
    fails = [c for c in ordered if c.result == "FAIL"]
    warns = [c for c in ordered if c.result == "WARN"]

    if reject_worthy:
        reasons = [c.reason for c in reject_worthy] + [c.reason for c in fails if c not in reject_worthy]
        primary = reject_worthy[0]
        if primary.name == "duplicate":
            action = "No action required — auto-rejected. If this was a legitimate resubmission, reopen the prior run."
        elif primary.name == "vendor":
            action = "Vendor is not in the approved master. Either onboard the vendor or return the invoice."
        else:
            action = "Review the rejection reason."
        return "REJECT", reasons, action

    if fails or warns:
        issues = fails + warns
        reasons = [c.reason for c in issues]
        first = issues[0]
        action = _action_for_review(first, warns)
        return "REVIEW", reasons, action

    pass_reasons = [c.reason for c in ordered if c.result == "PASS"]
    return "APPROVE", ["All checks passed within tolerance."] + pass_reasons, "No action required — auto-approved."


def _action_for_review(first: CheckResult, warns: list[CheckResult]) -> str:
    ev = first.evidence or {}
    if first.name == "po":
        cands = ev.get("candidates", [])
        if cands:
            po_list = ", ".join(c["po_number"] for c in cands)
            return f"Confirm which of these POs applies: {po_list}. Or provide a different PO reference."
        return "Confirm the correct PO reference with the requester."
    if first.name == "duplicate":
        return "Confirm with the vendor whether this is a distinct invoice or a resubmission of the referenced prior invoice."
    if first.name == "line_items":
        unmatched = ev.get("unmatched", [])
        if unmatched:
            return (
                f"Confirm with the requester whether line \"{unmatched[0].get('description')}\" is in scope "
                f"for this PO or should be returned as out-of-scope."
            )
        return "Confirm line-item quantities against the PO."
    if first.name == "amount":
        return "Confirm whether the PO should be amended, or split the invoice against a different PO."
    if first.name == "currency":
        return "Confirm FX rate and date to convert invoice currency to PO currency, or reject and request re-issuance."
    if first.name == "vendor":
        ev = first.evidence or {}
        # Tax-ID mismatch is a fraud/impersonation signal — same BEC defence as bank mismatch.
        if ev.get("invoice_tax_id") and ev.get("master_tax_id"):
            return (
                f"Tax ID on the invoice ({ev.get('invoice_tax_id')}) does not match the "
                f"vendor master ({ev.get('master_tax_id')}). Treat as a possible impersonation "
                "attempt. Call the vendor on a KNOWN phone number (from your records, NOT from "
                "the invoice or email) to confirm the current tax registration BEFORE paying. "
                "Do NOT reply to the invoice email to confirm — that's the exact channel a "
                "BEC attacker controls."
            )
        # Fuzzy-name-only warn — typically OCR / spelling drift, not fraud.
        return "Confirm the vendor identity — the extracted name is close to but not an exact match to a known vendor."
    if first.name == "payment_instructions":
        ev = first.evidence or {}
        inv_bank = ev.get("invoice_bank_account") or "the account shown"
        master_bank = ev.get("master_bank_account") or "the account on file"
        return (
            f"Bank account on the invoice ({inv_bank}) differs from the vendor master "
            f"({master_bank}). Call the vendor on a KNOWN phone number (from your records, NOT "
            "from the invoice or email) to confirm the current payment details BEFORE paying. "
            "Do NOT reply to the invoice email to confirm — that's how BEC attacks succeed."
        )
    if first.name == "required_fields":
        return "Supply the missing field(s) from the source PDF."
    if first.name == "dates":
        return "Confirm the invoice belongs to this PO — the invoice date is outside the standard billing window."
    if first.name == "tax":
        return "Confirm the tax computation with the vendor."
    return "Review the flagged checks."
