"""Report rendering. No LLM in this path — everything is a pure function of RunRecord."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .schemas import RunRecord
from .config import REPORTS_DIR, ROOT, RUNS_DIR


_env = Environment(
    loader=FileSystemLoader(str(ROOT / "templates")),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


CHECK_ORDER = [
    "file_dedup",
    "vendor", "payment_instructions", "po", "currency", "amount",
    "duplicate", "line_items", "required_fields", "dates", "tax",
]
CHECK_LABELS = {
    "file_dedup": "File-level dedup",
    "vendor": "Vendor",
    "payment_instructions": "Payment instructions",
    "po": "PO",
    "currency": "Currency",
    "amount": "Amount",
    "duplicate": "Duplicate",
    "line_items": "Line items",
    "required_fields": "Required fields",
    "dates": "Dates",
    "tax": "Tax",
}
VERDICT_ICON = {"PASS": "&#10003;", "WARN": "&#9888;", "FAIL": "&#10007;"}
VERDICT_CLASS = {"PASS": "pass", "WARN": "warn", "FAIL": "fail"}
DECISION_CLASS = {"APPROVE": "approve", "REVIEW": "review", "REJECT": "reject", "PENDING": "pending"}


def _relative_link(path_str: Optional[str]) -> Optional[str]:
    """Return an href for a filesystem path, relative to REPORTS_DIR when possible.

    Uses os.path.relpath so `reports/foo.html` can reference
    `../processed/run_X-invoice.pdf` cleanly. Falls back to `file://` for paths
    outside the project tree.
    """
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_absolute():
        p = (ROOT / p).resolve()
    try:
        return os.path.relpath(p, REPORTS_DIR)
    except ValueError:
        return f"file://{p}"


def _load_prior_run(prior_run_id: str) -> Optional[dict]:
    path = RUNS_DIR / f"{prior_run_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _ordered_checks(rr: RunRecord) -> list:
    out = []
    for name in CHECK_ORDER:
        c = rr.checks.get(name)
        if c is None:
            continue
        entry = {
            "name": name,
            "label": CHECK_LABELS[name],
            "verdict": c.result,
            "icon": VERDICT_ICON.get(c.result, ""),
            "cls": VERDICT_CLASS.get(c.result, ""),
            "reason": c.reason,
            "evidence": c.evidence,
            "prior_report_link": None,
            "prior_pdf_link": None,
            "prior_invoice_number": None,
        }
        # Any check that names a prior_run_id in evidence gets compare-links.
        # Currently: R5 "duplicate" (near/exact-dup) and ingest's "file_dedup".
        if isinstance(c.evidence, dict) and c.evidence.get("prior_run_id"):
            prior_run_id = c.evidence.get("prior_run_id")
            entry["prior_report_link"] = f"{prior_run_id}.html"
            prior = _load_prior_run(prior_run_id)
            if prior:
                entry["prior_pdf_link"] = _relative_link(prior.get("pdf_path"))
                if prior.get("extracted_invoice"):
                    entry["prior_invoice_number"] = prior["extracted_invoice"].get("invoice_number")
            elif c.evidence.get("prior_invoice_number"):
                entry["prior_invoice_number"] = c.evidence.get("prior_invoice_number")
        out.append(entry)
    return out


def _line_item_view(rr: RunRecord) -> list:
    if not rr.extracted_invoice or not rr.extracted_invoice.line_items:
        return []
    matches_by_idx = {m.invoice_line_index: m for m in rr.line_item_matches}
    rows = []
    for idx, li in enumerate(rr.extracted_invoice.line_items):
        m = matches_by_idx.get(idx)
        rows.append({
            "index": idx,
            "description": li.description,
            "quantity": li.quantity,
            "line_total": li.line_total,
            "po_line_id": m.po_line_id if m else None,
            "method": m.method if m else "unmatched",
            "reasoning": m.reasoning if m else "",
            "matched": bool(m and m.po_line_id),
        })
    return rows


def _extracted_fields(rr: RunRecord) -> list:
    inv = rr.extracted_invoice
    if not inv:
        return []
    src = inv.source_quotes or {}
    conf = inv.field_confidence or {}
    fields = [
        ("invoice_number", inv.invoice_number),
        ("invoice_date", inv.invoice_date),
        ("due_date", inv.due_date or "-"),
        ("vendor.name", inv.vendor.name),
        ("vendor.tax_id", inv.vendor.tax_id or "-"),
        ("vendor_id (resolved)", inv.vendor_id or "-"),
        ("vendor_match_method", inv.vendor_match_method or "-"),
        ("currency", inv.currency),
        ("po_references", ", ".join(inv.po_references) if inv.po_references else "-"),
        ("subtotal", f"{inv.subtotal:,.2f}"),
        ("tax_total", f"{inv.tax_total:,.2f}"),
        ("grand_total", f"{inv.grand_total:,.2f}"),
        ("payment_terms", inv.payment_terms or "-"),
    ]
    return [
        {"name": name, "value": value, "source_quote": src.get(name, ""), "confidence": conf.get(name, "")}
        for name, value in fields
    ]


def render_report(rr: RunRecord) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    template = _env.get_template("invoice_report.html.j2")
    html = template.render(
        rr=rr,
        checks=_ordered_checks(rr),
        line_items=_line_item_view(rr),
        extracted_fields=_extracted_fields(rr),
        decision_class=DECISION_CLASS.get(rr.decision, "pending"),
        primary_reason=(rr.decision_reasons[0] if rr.decision_reasons else ""),
        pdf_link=_relative_link(rr.pdf_path),
        vision_extracted=(rr.extraction_method == "vision"),
    )
    path = REPORTS_DIR / f"{rr.run_id}.html"
    path.write_text(html)
    return path


def render_summary(runs: Iterable[RunRecord]) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    template = _env.get_template("summary.html.j2")
    runs_list = list(runs)
    counts = {"APPROVE": 0, "REVIEW": 0, "REJECT": 0, "PENDING": 0}
    for rr in runs_list:
        counts[rr.decision] = counts.get(rr.decision, 0) + 1
    rows = []
    for rr in runs_list:
        inv = rr.extracted_invoice
        rows.append({
            "run_id": rr.run_id,
            "invoice_file": rr.invoice_file,
            "vendor": inv.vendor.name if inv else "-",
            "amount": f"{inv.grand_total:,.2f}" if inv else "-",
            "decision": rr.decision,
            "decision_class": DECISION_CLASS.get(rr.decision, "pending"),
            "primary_reason": (rr.decision_reasons[0] if rr.decision_reasons else ""),
            "report_file": f"{rr.run_id}.html",
        })
    html = template.render(rows=rows, counts=counts, total=len(runs_list))
    path = REPORTS_DIR / "summary.html"
    path.write_text(html)
    return path
