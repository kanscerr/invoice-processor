"""Line-item matching: deterministic exact match first, then AI tiebreak with a shortlist.

The shortlist is the anti-hallucination guard: the model can only return a
`po_line_id` that is present in the shortlist, or the literal string "UNMATCHED".
"""

from __future__ import annotations

import json
from typing import Optional

from rapidfuzz import fuzz

from .schemas import NormalizedInvoice, PurchaseOrder, LineItemMatch, LineItem, POLineItem
from .normalize import normalize_text_for_match
from .config import load_config, resolve_model
from .llm import call_json, LLMUnavailable


LINEITEM_SYSTEM = (
    "You match invoice line items to purchase order line items. "
    "You must only return po_line_id values from the provided shortlist, or the "
    "literal string \"UNMATCHED\". Never invent identifiers."
)


LINEITEM_PROMPT = """Match each unmatched invoice line to at most one PO line from the shortlist.

Shortlist of available PO line IDs and their descriptions:
{shortlist}

Unmatched invoice lines:
{unmatched}

Return JSON of the form:
[
  {{"invoice_line_index": <int>, "po_line_id": "<L1 | L2 | ... | UNMATCHED>", "reasoning": "<short>"}}
]

Rules:
- Only use po_line_id values shown in the shortlist above, or the literal "UNMATCHED".
- If a PO line has already been consumed by an earlier match in your response, do NOT reuse it — pick UNMATCHED.
- Match by semantic meaning (e.g. "widget assembly, black" = "SKU-482 blk widget assy") not just word overlap.
- If uncertain, prefer UNMATCHED — human review is safer than a wrong match.

Return ONLY the JSON array.
"""


def _exact_match_pass(invoice_lines: list[LineItem], po_lines: list[POLineItem]) -> tuple[list[LineItemMatch], set[int], set[str]]:
    matches: list[LineItemMatch] = []
    matched_indices: set[int] = set()
    used_po_ids: set[str] = set()
    for idx, iline in enumerate(invoice_lines):
        idesc = normalize_text_for_match(iline.description)
        for po_line in po_lines:
            if po_line.line_id in used_po_ids:
                continue
            pdesc = normalize_text_for_match(po_line.description)
            score = fuzz.token_sort_ratio(idesc, pdesc) / 100.0
            if score >= 0.90:
                matches.append(LineItemMatch(
                    invoice_line_index=idx,
                    invoice_description=iline.description,
                    po_line_id=po_line.line_id,
                    method="exact",
                    reasoning=f"deterministic string match ({score:.2f})",
                ))
                matched_indices.add(idx)
                used_po_ids.add(po_line.line_id)
                break
    return matches, matched_indices, used_po_ids


def _shortlist_for_prompt(po_lines: list[POLineItem], used_ids: set[str]) -> str:
    entries = []
    for pl in po_lines:
        marker = " (already matched — DO NOT REUSE)" if pl.line_id in used_ids else ""
        entries.append(f"  - {pl.line_id}: \"{pl.description}\" (qty ordered {pl.quantity_ordered}, invoiced {pl.quantity_invoiced}){marker}")
    return "\n".join(entries)


def _unmatched_for_prompt(invoice_lines: list[LineItem], matched_indices: set[int]) -> str:
    entries = []
    for idx, iline in enumerate(invoice_lines):
        if idx in matched_indices:
            continue
        entries.append(f"  - index {idx}: \"{iline.description}\" (qty {iline.quantity}, unit price {iline.unit_price}, line total {iline.line_total})")
    return "\n".join(entries) if entries else "(none)"


def _ai_tiebreak(
    invoice_lines: list[LineItem],
    po_lines: list[POLineItem],
    matched_indices: set[int],
    used_ids: set[str],
) -> list[LineItemMatch]:
    """Ask the model to resolve remaining lines. Validated against the shortlist."""
    unmatched_indices = [i for i in range(len(invoice_lines)) if i not in matched_indices]
    if not unmatched_indices:
        return []

    prompt = LINEITEM_PROMPT.format(
        shortlist=_shortlist_for_prompt(po_lines, used_ids),
        unmatched=_unmatched_for_prompt(invoice_lines, matched_indices),
    )

    cfg = load_config()["llm"]
    valid_ids = {pl.line_id for pl in po_lines}
    try:
        raw = call_json(
            model=resolve_model("lineitem"),
            prompt=prompt,
            system=LINEITEM_SYSTEM,
            temperature=cfg["temperature"],
            max_retries=cfg["max_retries"],
            max_tokens=1024,
        )
    except LLMUnavailable:
        # No LLM available — mark all remaining as unmatched. Route to review.
        return [
            LineItemMatch(
                invoice_line_index=i,
                invoice_description=invoice_lines[i].description,
                po_line_id=None,
                method="unmatched",
                reasoning="LLM unavailable; deterministic match failed.",
            )
            for i in unmatched_indices
        ]

    if not isinstance(raw, list):
        return [
            LineItemMatch(
                invoice_line_index=i, invoice_description=invoice_lines[i].description,
                po_line_id=None, method="unmatched",
                reasoning="Malformed AI response.",
            ) for i in unmatched_indices
        ]

    ai_matches: list[LineItemMatch] = []
    ai_used: set[str] = set()
    seen_indices: set[int] = set()
    for entry in raw:
        try:
            idx = int(entry["invoice_line_index"])
            po_id = str(entry.get("po_line_id", "UNMATCHED"))
            reasoning = str(entry.get("reasoning", ""))
        except (KeyError, TypeError, ValueError):
            continue
        if idx in seen_indices or idx not in unmatched_indices:
            continue
        seen_indices.add(idx)

        if po_id == "UNMATCHED" or po_id not in valid_ids or po_id in used_ids or po_id in ai_used:
            ai_matches.append(LineItemMatch(
                invoice_line_index=idx,
                invoice_description=invoice_lines[idx].description,
                po_line_id=None,
                method="unmatched",
                reasoning=reasoning or "AI returned UNMATCHED or invalid line_id.",
            ))
        else:
            ai_matches.append(LineItemMatch(
                invoice_line_index=idx,
                invoice_description=invoice_lines[idx].description,
                po_line_id=po_id,
                method="ai",
                reasoning=reasoning,
            ))
            ai_used.add(po_id)

    for idx in unmatched_indices:
        if idx not in seen_indices:
            ai_matches.append(LineItemMatch(
                invoice_line_index=idx,
                invoice_description=invoice_lines[idx].description,
                po_line_id=None,
                method="unmatched",
                reasoning="AI response did not cover this line.",
            ))
    return ai_matches


def match_line_items(invoice: NormalizedInvoice, po: PurchaseOrder) -> list[LineItemMatch]:
    if not invoice.line_items:
        return []
    exact, matched_indices, used_ids = _exact_match_pass(invoice.line_items, po.line_items)
    ai = _ai_tiebreak(invoice.line_items, po.line_items, matched_indices, used_ids)
    all_matches = exact + ai
    all_matches.sort(key=lambda m: m.invoice_line_index)
    return all_matches
