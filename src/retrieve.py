"""Deterministic PO candidate retrieval and scoring."""

from __future__ import annotations

from datetime import date, timedelta
from dataclasses import dataclass
from typing import Optional

from .schemas import NormalizedInvoice, PurchaseOrder, POCandidate
from .config import load_pos_live, load_config
from .normalize import parse_date


@dataclass
class RetrievalResult:
    candidates: list[POCandidate]
    matched_po: Optional[str]
    match_type: str
    reason: str


def _amount_score(invoice_total: float, po_remaining: float, po_amount: float) -> float:
    if po_amount <= 0:
        return 0.0
    diff_ratio = abs(invoice_total - po_remaining) / po_amount
    return max(0.0, 1.0 - diff_ratio)


def _date_score(invoice_iso: Optional[str], po: PurchaseOrder, cfg: dict) -> float:
    if not invoice_iso:
        return 0.0
    try:
        idate = date.fromisoformat(invoice_iso)
        vf = date.fromisoformat(po.valid_from)
        vu = date.fromisoformat(po.valid_until)
    except (ValueError, TypeError):
        return 0.0
    before = timedelta(days=cfg["date_buffer_before_days"])
    after = timedelta(days=cfg["date_buffer_after_days"])
    if vf - before <= idate <= vu + after:
        return 1.0
    days_off = min(abs((idate - (vf - before)).days), abs((idate - (vu + after)).days))
    return max(0.0, 1.0 - (days_off / 365.0))


def _score_po(invoice: NormalizedInvoice, po: PurchaseOrder) -> tuple[float, dict]:
    cfg = load_config()
    weights = cfg["po"]["scoring_weights"]
    v_score = 1.0 if (invoice.vendor_id and invoice.vendor_id == po.vendor_id) else 0.0
    a_score = _amount_score(invoice.grand_total, po.remaining_amount, po.po_amount)
    d_score = _date_score(invoice.invoice_date, po, cfg["po"])
    total = weights["vendor"] * v_score + weights["amount"] * a_score + weights["date"] * d_score
    return total, {"vendor": v_score, "amount": a_score, "date": d_score}


def _reference_matches(po_number: str, reference: str) -> tuple[bool, bool]:
    """Return (exact, partial). Partial means the ref appears in the PO number or vice-versa."""
    ref = reference.strip().upper()
    pon = po_number.strip().upper()
    if ref == pon:
        return True, True
    # digit-only substring match e.g. "482" in "PO-4821"
    ref_digits = "".join(c for c in ref if c.isdigit())
    pon_digits = "".join(c for c in pon if c.isdigit())
    if ref_digits and (ref_digits in pon_digits):
        return False, True
    if ref in pon or pon in ref:
        return False, True
    return False, False


def retrieve_candidates(invoice: NormalizedInvoice) -> RetrievalResult:
    """Produce a ranked candidate list plus a proposed match (if strong enough)."""
    pos = load_pos_live()
    cfg = load_config()["po"]

    # Path A: invoice cites one or more PO references.
    if invoice.po_references:
        exact_matches: list[PurchaseOrder] = []
        partial_matches: list[PurchaseOrder] = []
        for ref in invoice.po_references:
            for po in pos:
                is_exact, is_partial = _reference_matches(po.po_number, ref)
                if is_exact and po not in exact_matches:
                    exact_matches.append(po)
                elif is_partial and not is_exact and po not in partial_matches and po not in exact_matches:
                    partial_matches.append(po)

        if len(exact_matches) == 1:
            po = exact_matches[0]
            score, _ = _score_po(invoice, po)
            return RetrievalResult(
                candidates=[POCandidate(po_number=po.po_number, score=round(score, 3), reason="exact PO reference match")],
                matched_po=po.po_number,
                match_type="exact_ref",
                reason=f"Invoice references {po.po_number} which was found in the PO master.",
            )

        if len(exact_matches) > 1:
            candidates = []
            for po in exact_matches:
                score, _ = _score_po(invoice, po)
                candidates.append(POCandidate(po_number=po.po_number, score=round(score, 3), reason="exact PO reference match"))
            candidates.sort(key=lambda c: c.score, reverse=True)
            return RetrievalResult(
                candidates=candidates,
                matched_po=None,
                match_type="ambiguous",
                reason="Invoice references multiple valid POs. Human confirmation required.",
            )

        # No exact match; consider partial matches.
        if partial_matches:
            scored = []
            for po in partial_matches:
                score, _ = _score_po(invoice, po)
                scored.append((score, po))
            scored.sort(key=lambda t: t[0], reverse=True)
            candidates = [
                POCandidate(po_number=po.po_number, score=round(s, 3), reason="partial PO reference match")
                for s, po in scored
            ]
            top_score = scored[0][0]
            gap = top_score - (scored[1][0] if len(scored) > 1 else 0.0)
            if top_score >= cfg["auto_match_score_min"] and gap >= cfg["auto_match_dominance_gap"]:
                return RetrievalResult(
                    candidates=candidates,
                    matched_po=scored[0][1].po_number,
                    match_type="score_dominated",
                    reason=(
                        f"{scored[0][1].po_number} scored {top_score:.2f} versus next candidate "
                        f"{(scored[1][0] if len(scored) > 1 else 0):.2f} — dominant match."
                    ),
                )
            return RetrievalResult(
                candidates=candidates,
                matched_po=None,
                match_type="ambiguous",
                reason=f"Invoice reference \"{invoice.po_references[0]}\" is ambiguous. {len(candidates)} candidates found; none dominates.",
            )

        return RetrievalResult(
            candidates=[],
            matched_po=None,
            match_type="no_match",
            reason=f"PO reference(s) {invoice.po_references} not found in the PO master.",
        )

    # Path B: no PO reference on the invoice — infer by vendor + amount + date.
    infer: list[tuple[float, PurchaseOrder]] = []
    for po in pos:
        if po.status != "OPEN":
            continue
        if invoice.vendor_id and po.vendor_id != invoice.vendor_id:
            continue
        window = cfg["amount_window_pct"] * po.po_amount
        if abs(invoice.grand_total - po.remaining_amount) > window and abs(invoice.grand_total - po.po_amount) > window:
            continue
        score, _ = _score_po(invoice, po)
        infer.append((score, po))

    if not infer:
        return RetrievalResult(
            candidates=[],
            matched_po=None,
            match_type="no_match",
            reason="No PO reference on invoice and no candidate found by vendor + amount + date.",
        )
    infer.sort(key=lambda t: t[0], reverse=True)
    candidates = [
        POCandidate(po_number=po.po_number, score=round(s, 3), reason="inferred by vendor + amount + date")
        for s, po in infer
    ]
    if len(infer) == 1:
        return RetrievalResult(
            candidates=candidates,
            matched_po=infer[0][1].po_number,
            match_type="inferred_single",
            reason=f"No PO reference on invoice; exactly one PO ({infer[0][1].po_number}) matches by vendor + amount + date.",
        )
    top_score = infer[0][0]
    gap = top_score - infer[1][0]
    if top_score >= cfg["auto_match_score_min"] and gap >= cfg["auto_match_dominance_gap"]:
        return RetrievalResult(
            candidates=candidates,
            matched_po=infer[0][1].po_number,
            match_type="score_dominated",
            reason=f"{infer[0][1].po_number} dominates on vendor + amount + date scoring.",
        )
    return RetrievalResult(
        candidates=candidates,
        matched_po=None,
        match_type="ambiguous",
        reason=f"No PO reference on invoice; {len(candidates)} candidates found by inference and none dominates.",
    )
