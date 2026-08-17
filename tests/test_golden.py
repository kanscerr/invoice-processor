"""End-to-end golden fixture tests.

Runs the pipeline against each of the 8 fixture PDFs in order and asserts the
expected decision + a substring of the primary reason. Fully deterministic
because extractions are served from the fixture cache.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.pipeline import process_file
from reset_demo import reset


FIXTURES = Path(__file__).parent / "fixtures" / "invoices"


EXPECTED = [
    ("01-happy-1.pdf",           "APPROVE", "All checks passed"),
    ("02-happy-2.pdf",           "APPROVE", "All checks passed"),
    ("03-split-3of3.pdf",        "APPROVE", "All checks passed"),
    ("04-ambiguous-po.pdf",      "REVIEW",  "ambiguous"),
    ("05-lineitem-mismatch.pdf", "REVIEW",  "did not match any PO line"),
    ("06-near-dup.pdf",          "REVIEW",  "Near-duplicate"),
    ("07-exact-dup.pdf",         "REJECT",  "Exact duplicate"),
    ("08-unknown-vendor.pdf",    "REJECT",  "No approved vendor matched"),
    ("09-bec-attack.pdf",        "REVIEW",  "Bank account on the invoice"),
    ("10-minimalist.pdf",        "APPROVE", "All checks passed"),
    ("11-letter-format.pdf",     "APPROVE", "All checks passed"),
    ("12-missing-invnum.pdf",    "REVIEW",  "Missing required field"),
    ("13-currency-mismatch.pdf", "REVIEW",  "does not match PO currency"),
    ("14-low-confidence.pdf",    "REVIEW",  "LOW confidence"),
    ("15-scanned-invoice.pdf",   "APPROVE", "All checks passed"),
]


@pytest.fixture(autouse=True)
def clean_state():
    """Reset state before every test so runs are reproducible."""
    reset()
    yield


def test_full_golden_run_in_order():
    from collections import Counter
    counts = Counter()
    for filename, expected_decision, expected_substr in EXPECTED:
        rr = process_file(FIXTURES / filename, move_files=False)
        counts[rr.decision] += 1
        primary = rr.decision_reasons[0] if rr.decision_reasons else ""
        assert rr.decision == expected_decision, (
            f"{filename}: expected {expected_decision}, got {rr.decision}. "
            f"Primary reason: {primary}"
        )
        assert expected_substr.lower() in primary.lower(), (
            f"{filename}: primary reason \"{primary}\" did not contain \"{expected_substr}\""
        )
    assert counts["APPROVE"] == 6
    assert counts["REVIEW"] == 7
    assert counts["REJECT"] == 2


def test_second_run_hits_file_level_dedup():
    for filename, expected_decision, _ in EXPECTED:
        process_file(FIXTURES / filename, move_files=False)
    for filename, _, _ in EXPECTED:
        rr = process_file(FIXTURES / filename, move_files=False)
        assert rr.decision == "REJECT"
        assert "File-level duplicate" in (rr.decision_reasons[0] if rr.decision_reasons else "")


def test_scanned_pdf_uses_vision_extract():
    """Image-only PDFs should route through the vision branch and produce a real decision.

    Locks down the OCR-via-LLM-vision path: pdfplumber returns empty text,
    ingest marks needs_vision=True, extract stage runs against the vision
    cache, downstream pipeline evaluates normally, and RunRecord marks
    extraction_method="vision" so the audit trail records the provenance.
    """
    import pdfplumber
    from src.pipeline import process_file

    scan = FIXTURES / "15-scanned-invoice.pdf"

    # (a) Confirm the fixture really has no text layer.
    with pdfplumber.open(scan) as pdf:
        text = "".join((p.extract_text() or "") for p in pdf.pages)
    assert text.strip() == "", "fixture must be text-less to exercise the vision path"

    # (b) Pipeline runs to completion via the vision branch.
    rr = process_file(scan, move_files=False)
    assert rr.decision in ("APPROVE", "REVIEW", "REJECT"), "must produce a real decision"
    assert rr.extraction_method == "vision"

    # (c) Extract stage ran successfully — no "skipped" marker anymore.
    extract_stage = rr.stages.get("extract")
    assert extract_stage is not None
    assert extract_stage.status == "ok"

    # (d) Downstream stages executed — checks were populated.
    assert rr.checks, "vision path must go through reconcile/decide"
    assert rr.extracted_invoice is not None
    assert rr.extracted_invoice.grand_total > 0

    # (e) With the vision cache for fixture 15 in place, this fixture is
    # designed to match PO-4821 for Acme (₹48,000) and auto-approve.
    assert rr.decision == "APPROVE"
    assert rr.matched_po == "PO-4821"


def test_scanned_pdf_reverts_to_review_when_vision_disabled(monkeypatch, tmp_path):
    """With llm.vision_enabled=false, scanned PDFs go back to the v1 REVIEW behaviour."""
    import json
    from src import config as C
    from src.pipeline import process_file

    fake_data = tmp_path / "data"
    fake_data.mkdir()
    for name in ("vendors.json", "pos_seed.json", "config.json"):
        src = C.DATA_DIR / name
        (fake_data / name).write_text(src.read_text())
    # Flip vision off in the copied config
    cfg = json.loads((fake_data / "config.json").read_text())
    cfg["llm"]["vision_enabled"] = False
    (fake_data / "config.json").write_text(json.dumps(cfg, indent=2))

    monkeypatch.setattr(C, "DATA_DIR", fake_data)
    C.load_config.cache_clear()

    try:
        rr = process_file(FIXTURES / "15-scanned-invoice.pdf", move_files=False)
        assert rr.decision == "REVIEW"
        primary = rr.decision_reasons[0].lower()
        assert "no extractable text" in primary or "vision_enabled=false" in primary
        # Extract stage should still be marked skipped in this branch
        assert rr.stages.get("extract") and rr.stages["extract"].status == "skipped"
    finally:
        C.load_config.cache_clear()


def test_scanned_pdf_falls_back_to_review_when_vision_llm_unavailable(monkeypatch):
    """When vision is enabled but the LLM is unavailable, produce a clear REVIEW, not a crash."""
    import os
    from src import extract, llm
    from src.pipeline import process_file

    scan = FIXTURES / "15-scanned-invoice.pdf"

    # Force a cache miss so we're forced onto the live vision path
    import hashlib
    h = hashlib.sha256()
    with open(scan, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""): h.update(chunk)
    cache_file = extract.EXTRACTED_CACHE_DIR / f"{h.hexdigest()}.json"
    backup = cache_file.with_suffix(".json.bak")
    if cache_file.exists():
        cache_file.rename(backup)

    # Simulate provider unavailable
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    try:
        rr = process_file(scan, move_files=False)
        assert rr.decision == "REVIEW"
        assert "extraction unavailable" in rr.decision_reasons[0].lower()
    finally:
        if backup.exists():
            backup.rename(cache_file)


def test_po_state_mutates_on_approve():
    from src.config import load_pos_live
    for filename, _, _ in EXPECTED:
        process_file(FIXTURES / filename, move_files=False)
    pos = {p.po_number: p for p in load_pos_live()}
    # PO-10001: consumed by happy-1 (55000)
    assert pos["PO-10001"].remaining_amount == 0
    # PO-11000: split-3of3 consumed remaining 25000 (from a starting 25000)
    assert pos["PO-11000"].remaining_amount == 0
    # PO-10482: NOT approved (line-item mismatch went to review)
    assert pos["PO-10482"].remaining_amount == 55000
