"""End-to-end pipeline: PDF path in, run record + report out."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional


# Serialises writes to pos_live.json and prior_invoices.json so parallel
# uploads (from the web UI's batch mode) don't lose state updates. Cheap:
# only held for the read → mutate → write critical section.
_state_lock = threading.Lock()


# Callback signature: (stage_name, status, duration_ms, extra_data)
# Fires after each stage completes. Used by the web UI to stream progress via SSE.
StageCallback = Callable[[str, str, Optional[float], dict], None]

from .schemas import (
    RunRecord, StageStatus, NormalizedInvoice, PurchaseOrder,
    LineItemMatch, CheckResult,
)
from .ingest import ingest_file, record_hash, write_run_record, archive_processed
from .extract import extract_invoice, extract_invoice_from_images, LLMUnavailable
from .llm import active_env_key, active_provider_name
from .config import ConfigError
from .normalize import normalize_invoice
from .retrieve import retrieve_candidates, RetrievalResult
from .reconcile import run_all_checks
from .decide import decide
from .lineitem_match import match_line_items
from .config import (
    load_pos_live, save_pos_live, load_prior_invoices, save_prior_invoices,
    PROCESSED_DIR,
)


def _stage(rr: RunRecord, name: str, status: str = "ok", error: Optional[str] = None,
           duration_ms: Optional[float] = None, on_stage: Optional[StageCallback] = None,
           extra: Optional[dict] = None) -> None:
    rr.stages[name] = StageStatus(status=status, error=error, duration_ms=duration_ms)
    if on_stage is not None:
        try:
            on_stage(name, status, duration_ms, extra or {})
        except Exception:
            # Callback errors must never break the pipeline itself.
            pass


def _time_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def _matched_po(pos: list[PurchaseOrder], po_number: Optional[str]) -> Optional[PurchaseOrder]:
    if not po_number:
        return None
    return next((p for p in pos if p.po_number == po_number), None)


def _update_po_state(po_number: str, invoice: NormalizedInvoice, matches: list[LineItemMatch]) -> None:
    """Mutate pos_live.json for an APPROVED invoice: decrement remaining and quantity_invoiced.

    Held under _state_lock so parallel APPROVEs (batch upload from the web UI)
    can't lose each other's decrements.
    """
    with _state_lock:
        pos = load_pos_live()
        po = next((p for p in pos if p.po_number == po_number), None)
        if not po:
            return
        po.remaining_amount = round(po.remaining_amount - invoice.grand_total, 2)
        for m in matches:
            if not m.po_line_id:
                continue
            po_line = next((l for l in po.line_items if l.line_id == m.po_line_id), None)
            if not po_line:
                continue
            this_qty = invoice.line_items[m.invoice_line_index].quantity
            po_line.quantity_invoiced = round(po_line.quantity_invoiced + this_qty, 3)
        save_pos_live(pos)


def _record_prior_invoice(rr: RunRecord, invoice: NormalizedInvoice) -> None:
    with _state_lock:
        prior = load_prior_invoices()
        prior.append({
            "run_id": rr.run_id,
            "vendor_id": invoice.vendor_id,
            "vendor_name": invoice.vendor.name,
            "invoice_number": invoice.invoice_number,
            "grand_total": invoice.grand_total,
            "invoice_date": invoice.invoice_date,
            "approved_at": datetime.now().isoformat(timespec="seconds"),
        })
        save_prior_invoices(prior)


def process_file(path: Path, *, move_files: bool = True,
                 on_stage: Optional[StageCallback] = None,
                 use_cache: bool = True) -> RunRecord:
    """Run the full pipeline on a single PDF path. Returns the finalised RunRecord.

    on_stage: optional callback (stage_name, status, duration_ms, extra_dict) that
    fires after each stage completes. Used by the web UI to stream live progress
    via SSE. Callback errors are swallowed so they cannot break the pipeline.

    Side effects on APPROVE:
    - pos_live.json updated (remaining_amount, quantity_invoiced)
    - prior_invoices.json appended (for R5 dedup)
    Side effects on every ingested run:
    - processed_hashes.json records the SHA256 (skips file-level dupes on subsequent runs)
    - runs/<run_id>.json written
    - source PDF moved to processed/ (or its failed/duplicate subfolder if applicable)
    """
    t0 = time.perf_counter()
    ingest_result = ingest_file(path, move_files=move_files)
    _stage(ingest_result.run_record, "ingest",
           status="ok" if ingest_result.ok else "failed",
           duration_ms=_time_ms(t0),
           on_stage=on_stage,
           extra={"short_circuit": ingest_result.short_circuit_reason,
                  "extraction_hint": ingest_result.extraction_hint})

    rr = ingest_result.run_record

    if not ingest_result.ok:
        rr.decision = ingest_result.short_circuit_decision or "REVIEW"
        # Best-effort PDF pointer so even ingest failures link back to something.
        try:
            rr.pdf_path = str(path.resolve())
        except Exception:
            pass
        write_run_record(rr)
        if on_stage is not None:
            try:
                on_stage("decide", "ok", 0.0,
                         {"decision": rr.decision,
                          "primary_reason": rr.decision_reasons[0] if rr.decision_reasons else ""})
            except Exception:
                pass
        return rr

    text = ingest_result.text or ""
    rr.pdf_path = str(path.resolve())

    t1 = time.perf_counter()
    try:
        if ingest_result.extraction_hint == "vision":
            extracted = extract_invoice_from_images(path, rr.sha256, use_cache=use_cache)
            rr.extraction_method = "vision"
        else:
            extracted = extract_invoice(text, rr.sha256, use_cache=use_cache)
            rr.extraction_method = "text"
        _stage(rr, "extract", "ok", duration_ms=_time_ms(t1), on_stage=on_stage,
               extra={"method": rr.extraction_method, "cached": use_cache})
    except LLMUnavailable as e:
        _stage(rr, "extract", "failed", error=str(e), duration_ms=_time_ms(t1),
               on_stage=on_stage, extra={"error": str(e)})
        rr.decision = "REVIEW"
        rr.decision_reasons = [
            f"Extraction unavailable: {e}. No cached extraction for this file."
        ]
        try:
            env_key = active_env_key()
            provider = active_provider_name()
            rr.recommended_action = (
                f"Set {env_key} for the configured provider ({provider}), or provide a cached "
                f"extraction fixture. To switch providers, change llm.provider in data/config.json."
            )
        except ConfigError:
            # llm.provider itself is missing from config — help fix that first.
            rr.recommended_action = (
                "Set llm.provider in data/config.json to a registered provider name "
                "(see src/llm.py PROVIDERS), then export the matching API key."
            )
        write_run_record(rr)
        if on_stage is not None:
            try:
                on_stage("decide", "ok", 0.0,
                         {"decision": rr.decision,
                          "primary_reason": rr.decision_reasons[0] if rr.decision_reasons else ""})
            except Exception:
                pass
        return rr
    except Exception as e:
        _stage(rr, "extract", "failed", error=str(e), duration_ms=_time_ms(t1),
               on_stage=on_stage, extra={"error": str(e)})
        rr.decision = "REVIEW"
        rr.decision_reasons = [f"Extraction failed: {e}"]
        write_run_record(rr)
        if on_stage is not None:
            try:
                on_stage("decide", "ok", 0.0,
                         {"decision": rr.decision,
                          "primary_reason": rr.decision_reasons[0] if rr.decision_reasons else ""})
            except Exception:
                pass
        return rr

    t2 = time.perf_counter()
    normalised = normalize_invoice(extracted)
    _stage(rr, "normalize", "ok", duration_ms=_time_ms(t2), on_stage=on_stage,
           extra={"vendor_id": normalised.vendor_id,
                  "match_method": normalised.vendor_match_method})
    rr.extracted_invoice = normalised

    t3 = time.perf_counter()
    retrieval: RetrievalResult = retrieve_candidates(normalised)
    _stage(rr, "retrieve", "ok", duration_ms=_time_ms(t3), on_stage=on_stage,
           extra={"matched_po": retrieval.matched_po,
                  "candidates": [c.po_number for c in retrieval.candidates]})
    rr.po_candidates = retrieval.candidates
    rr.matched_po = retrieval.matched_po
    rr.matched_po_reason = retrieval.reason

    pos = load_pos_live()
    po = _matched_po(pos, retrieval.matched_po)

    t4 = time.perf_counter()
    if po is not None:
        line_matches = match_line_items(normalised, po)
    else:
        line_matches = []
    _stage(rr, "lineitem_match", "ok", duration_ms=_time_ms(t4), on_stage=on_stage,
           extra={"matched": sum(1 for m in line_matches if m.po_line_id),
                  "unmatched": sum(1 for m in line_matches if not m.po_line_id)})
    rr.line_item_matches = line_matches

    t5 = time.perf_counter()
    prior_invoices = load_prior_invoices()
    checks = run_all_checks(normalised, retrieval, po, line_matches, prior_invoices)
    rr.checks = checks
    _stage(rr, "reconcile", "ok", duration_ms=_time_ms(t5), on_stage=on_stage,
           extra={"pass": sum(1 for c in checks.values() if c.result == "PASS"),
                  "warn": sum(1 for c in checks.values() if c.result == "WARN"),
                  "fail": sum(1 for c in checks.values() if c.result == "FAIL")})

    t6 = time.perf_counter()
    decision, reasons, action = decide(checks)
    rr.decision = decision
    rr.decision_reasons = reasons
    rr.recommended_action = action
    _stage(rr, "decide", "ok", duration_ms=_time_ms(t6), on_stage=on_stage,
           extra={"decision": rr.decision,
                  "primary_reason": rr.decision_reasons[0] if rr.decision_reasons else "",
                  "recommended_action": rr.recommended_action or ""})

    if decision == "APPROVE" and po is not None:
        _update_po_state(po.po_number, normalised, line_matches)
        _record_prior_invoice(rr, normalised)

    record_hash(rr.sha256, rr.run_id)
    if move_files:
        archived = archive_processed(path, rr.run_id)
        rr.pdf_path = str(archived.resolve())
    write_run_record(rr)

    return rr
