"""Rule-check tests. Deterministic, no LLM, no filesystem writes."""

from __future__ import annotations

from src.schemas import (
    NormalizedInvoice, VendorExtracted, LineItem, PurchaseOrder, POLineItem, LineItemMatch,
)
from src.retrieve import RetrievalResult, retrieve_candidates
from src.schemas import POCandidate
from src import reconcile


# --- helpers ---

def base_invoice(**overrides) -> NormalizedInvoice:
    data = {
        "invoice_number": "INV-2026-0001",
        "invoice_date": "2026-08-01",
        "vendor": VendorExtracted(name="Acme Corp"),
        "currency": "INR",
        "po_references": ["PO-10001"],
        "line_items": [],
        "subtotal": 50000.0,
        "tax_total": 5000.0,
        "grand_total": 55000.0,
        "vendor_id": "V-042",
        "vendor_match_method": "exact",
        "vendor_fuzzy_score": None,
    }
    data.update(overrides)
    return NormalizedInvoice(**data)


def base_po(**overrides) -> PurchaseOrder:
    data = {
        "po_number": "PO-10001",
        "vendor_id": "V-042",
        "currency": "INR",
        "po_amount": 55000,
        "remaining_amount": 55000,
        "status": "OPEN",
        "valid_from": "2026-06-01",
        "valid_until": "2026-12-31",
        "line_items": [
            POLineItem(line_id="L1", description="Keyboard", quantity_ordered=5, unit_price=6000, line_total=30000),
            POLineItem(line_id="L2", description="USB hub", quantity_ordered=10, unit_price=2000, line_total=20000),
            POLineItem(line_id="L3", description="Shipping", quantity_ordered=1, unit_price=5000, line_total=5000),
        ],
    }
    data.update(overrides)
    return PurchaseOrder(**data)


# --- R1: vendor ---

def test_vendor_exact_match_passes():
    inv = base_invoice()
    c = reconcile.check_vendor(inv)
    assert c.result == "PASS"


def test_vendor_alias_match_passes():
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corporation"), vendor_match_method="alias_exact")
    c = reconcile.check_vendor(inv)
    assert c.result == "PASS"


def test_vendor_fuzzy_high_passes():
    inv = base_invoice(vendor_match_method="fuzzy", vendor_fuzzy_score=0.92)
    c = reconcile.check_vendor(inv)
    assert c.result == "PASS"


def test_vendor_fuzzy_low_warns():
    inv = base_invoice(vendor_match_method="fuzzy", vendor_fuzzy_score=0.75)
    c = reconcile.check_vendor(inv)
    assert c.result == "WARN"


def test_vendor_no_match_fails_reject_worthy():
    inv = base_invoice(vendor_id=None, vendor_match_method="none", vendor_fuzzy_score=0.5)
    c = reconcile.check_vendor(inv)
    assert c.result == "FAIL"
    assert c.reject_worthy is True


def test_vendor_tax_id_mismatch_warns():
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", tax_id="WRONGID9999X"))
    c = reconcile.check_vendor(inv)
    assert c.result == "WARN"
    assert "tax id" in c.reason.lower()


def _master_tax_id(vendor_id: str) -> str:
    """Look up the current master tax_id so the test doesn't depend on hardcoded values."""
    from src.config import load_vendors
    v = next(x for x in load_vendors() if x.vendor_id == vendor_id)
    return v.tax_id


def _master_bank(vendor_id: str) -> str:
    from src.config import load_vendors
    v = next(x for x in load_vendors() if x.vendor_id == vendor_id)
    return v.bank_account


def test_vendor_tax_id_match_passes():
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", tax_id=_master_tax_id("V-042")))
    c = reconcile.check_vendor(inv)
    assert c.result == "PASS"
    assert c.evidence.get("tax_id_verified") is True


def test_vendor_no_invoice_tax_id_still_passes():
    """When the invoice doesn't print a tax_id at all, we can't cross-check — don't warn."""
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", tax_id=None))
    c = reconcile.check_vendor(inv)
    assert c.result == "PASS"
    assert c.evidence.get("tax_id_verified") is False


# --- R2: PO ---

def test_po_exact_ref_open_passes():
    inv = base_invoice()
    ret = RetrievalResult(
        candidates=[POCandidate(po_number="PO-10001", score=0.9, reason="exact")],
        matched_po="PO-10001",
        match_type="exact_ref",
        reason="exact match",
    )
    po = base_po()
    c = reconcile.check_po(inv, ret, po)
    assert c.result == "PASS"


def test_po_exact_ref_closed_warns():
    inv = base_invoice()
    po = base_po(status="CLOSED")
    ret = RetrievalResult(
        candidates=[POCandidate(po_number="PO-10001", score=0.9, reason="exact")],
        matched_po="PO-10001",
        match_type="exact_ref",
        reason="exact match but closed",
    )
    c = reconcile.check_po(inv, ret, po)
    assert c.result == "WARN"


def test_po_ambiguous_warns():
    inv = base_invoice(po_references=["482"])
    ret = RetrievalResult(
        candidates=[
            POCandidate(po_number="PO-4821", score=0.6, reason="partial"),
            POCandidate(po_number="PO-4827", score=0.55, reason="partial"),
            POCandidate(po_number="PO-5482", score=0.4, reason="partial"),
        ],
        matched_po=None,
        match_type="ambiguous",
        reason="multiple partial matches",
    )
    c = reconcile.check_po(inv, ret, None)
    assert c.result == "WARN"
    assert len(c.evidence["candidates"]) == 3


def test_po_no_match_warns():
    inv = base_invoice(po_references=["PO-99999"])
    ret = RetrievalResult(candidates=[], matched_po=None, match_type="no_match", reason="not found")
    c = reconcile.check_po(inv, ret, None)
    assert c.result == "WARN"


# --- R3: Currency ---

def test_currency_match_passes():
    c = reconcile.check_currency(base_invoice(), base_po())
    assert c.result == "PASS"


def test_currency_mismatch_warns():
    c = reconcile.check_currency(base_invoice(currency="USD"), base_po())
    assert c.result == "WARN"


def test_currency_no_po_passes():
    c = reconcile.check_currency(base_invoice(), None)
    assert c.result == "PASS"


# --- R4: Amount ---

def test_amount_self_consistency_warn():
    inv = base_invoice(subtotal=50000, tax_total=5000, grand_total=56000)
    c = reconcile.check_amount(inv, base_po())
    assert c.result == "WARN"
    assert "does not tie" in c.reason


def test_amount_within_tolerance_passes():
    inv = base_invoice(subtotal=50000, tax_total=5100, grand_total=55100)  # +100 within ₹500 abs tolerance
    c = reconcile.check_amount(inv, base_po())
    assert c.result == "PASS"


def test_amount_split_third_fits_remaining():
    """Split invoicing: PO has ₹25,000 remaining, invoice is exactly ₹25,000."""
    inv = base_invoice(subtotal=22727, tax_total=2273, grand_total=25000)
    po = base_po(po_amount=100000, remaining_amount=25000)
    c = reconcile.check_amount(inv, po)
    assert c.result == "PASS"


def test_amount_over_tolerance_warns():
    inv = base_invoice(subtotal=50000, tax_total=6500, grand_total=56500)
    c = reconcile.check_amount(inv, base_po())
    assert c.result == "WARN"


def test_amount_over_hard_limit_warns_strongly():
    inv = base_invoice(subtotal=55000, tax_total=8500, grand_total=63500)
    c = reconcile.check_amount(inv, base_po())
    assert c.result == "WARN"
    assert "amendment" in c.reason.lower() or "change order" in c.reason.lower()


# --- R5: Duplicate ---

def _prior(invoice_number: str, vendor_name: str = "Acme Corp", amount: float = 55000,
           invoice_date: str = "2026-08-01", approved_at: str = "2026-08-05T10:00:00",
           run_id: str = "run_prior") -> dict:
    return {
        "run_id": run_id,
        "vendor_id": "V-042",
        "vendor_name": vendor_name,
        "invoice_number": invoice_number,
        "grand_total": amount,
        "invoice_date": invoice_date,
        "approved_at": approved_at,
    }


def test_duplicate_exact_fails_reject_worthy():
    inv = base_invoice(invoice_number="INV-2026-0001")
    prior = [_prior("INV-2026-0001")]
    c = reconcile.check_duplicate(inv, prior)
    assert c.result == "FAIL"
    assert c.reject_worthy is True


def test_duplicate_near_dup_invoice_number_warns():
    inv = base_invoice(invoice_number="INV-2026-0001")
    prior = [_prior("INV-2026-0002")]  # Levenshtein 1
    c = reconcile.check_duplicate(inv, prior)
    assert c.result == "WARN"
    assert "near-duplicate" in c.reason.lower()


def test_duplicate_no_match_passes():
    inv = base_invoice(invoice_number="INV-2026-0001")
    prior = [_prior("INV-9999-9999", vendor_name="Globex", amount=1000)]
    c = reconcile.check_duplicate(inv, prior)
    assert c.result == "PASS"


def test_duplicate_prior_out_of_window_ignored():
    inv = base_invoice(invoice_number="INV-2026-0001", invoice_date="2026-08-01")
    prior = [_prior("INV-2026-0001", approved_at="2025-01-01T00:00:00")]
    c = reconcile.check_duplicate(inv, prior)
    assert c.result == "PASS"


# --- R6: Line items ---

def test_line_items_all_matched_passes():
    inv = base_invoice(line_items=[
        LineItem(description="Keyboard", quantity=1, unit_price=6000, line_total=6000),
    ])
    matches = [LineItemMatch(invoice_line_index=0, invoice_description="Keyboard", po_line_id="L1", method="exact")]
    c = reconcile.check_line_items(inv, base_po(), matches)
    assert c.result == "PASS"


def test_line_items_unmatched_warns():
    inv = base_invoice(line_items=[
        LineItem(description="Keyboard", quantity=1, unit_price=6000, line_total=6000),
        LineItem(description="Mouse pad, ergonomic", quantity=1, unit_price=3000, line_total=3000),
    ])
    matches = [
        LineItemMatch(invoice_line_index=0, invoice_description="Keyboard", po_line_id="L1", method="exact"),
        LineItemMatch(invoice_line_index=1, invoice_description="Mouse pad, ergonomic", po_line_id=None, method="unmatched"),
    ]
    c = reconcile.check_line_items(inv, base_po(), matches)
    assert c.result == "WARN"
    assert "Mouse pad" in c.reason


def test_line_items_quantity_exceeded_warns():
    inv = base_invoice(line_items=[
        LineItem(description="Keyboard", quantity=10, unit_price=6000, line_total=60000),
    ])
    matches = [LineItemMatch(invoice_line_index=0, invoice_description="Keyboard", po_line_id="L1", method="exact")]
    c = reconcile.check_line_items(inv, base_po(), matches)
    assert c.result == "WARN"


def test_line_items_no_po_passes():
    inv = base_invoice(line_items=[LineItem(description="X", quantity=1, unit_price=1, line_total=1)])
    c = reconcile.check_line_items(inv, None, [])
    assert c.result == "PASS"


# --- R7: Required fields ---

def test_required_fields_all_present_passes():
    inv = base_invoice()
    c = reconcile.check_required_fields(inv)
    assert c.result == "PASS"


def test_required_fields_missing_number_warns():
    inv = base_invoice(invoice_number="")
    c = reconcile.check_required_fields(inv)
    assert c.result == "WARN"
    assert "invoice_number" in c.reason


def test_required_fields_low_confidence_warns():
    inv = base_invoice(field_confidence={"grand_total": "LOW"})
    c = reconcile.check_required_fields(inv)
    assert c.result == "WARN"
    assert "grand_total" in c.reason


# --- R8: Dates ---

def test_dates_within_window_passes():
    inv = base_invoice(invoice_date="2026-08-01")
    c = reconcile.check_dates(inv, base_po(valid_from="2026-06-01", valid_until="2026-12-31"))
    assert c.result == "PASS"


def test_dates_after_grace_period_passes(monkeypatch):
    from src import reconcile as R
    import datetime as _dt
    monkeypatch.setattr(R, "_today", lambda: _dt.date(2027, 1, 20))
    inv = base_invoice(invoice_date="2027-01-25")  # within 30d of PO Dec 31, matches "today"
    c = reconcile.check_dates(inv, base_po(valid_from="2026-06-01", valid_until="2026-12-31"))
    assert c.result == "PASS"


def test_dates_way_after_warns():
    inv = base_invoice(invoice_date="2027-06-01")
    c = reconcile.check_dates(inv, base_po(valid_from="2026-06-01", valid_until="2026-12-31"))
    assert c.result == "WARN"


# --- R10: Payment instructions (bank account) ---

def test_payment_instructions_match_passes():
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", bank_account=_master_bank("V-042")))
    c = reconcile.check_payment_instructions(inv)
    assert c.result == "PASS"
    assert c.evidence.get("bank_account_verified") is True


def test_payment_instructions_mismatch_warns():
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", bank_account="HDFC9999999 / 00000000000000"))
    c = reconcile.check_payment_instructions(inv)
    assert c.result == "WARN"
    assert "bec" in c.reason.lower() or "business email compromise" in c.reason.lower()


def test_payment_instructions_normalization():
    """Whitespace and punctuation shouldn't cause a false mismatch."""
    master = _master_bank("V-042")
    invoice_form = f"  {master.lower().replace(' / ', '/')}  "
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", bank_account=invoice_form))
    c = reconcile.check_payment_instructions(inv)
    assert c.result == "PASS"


def test_payment_instructions_missing_from_invoice_passes():
    inv = base_invoice(vendor=VendorExtracted(name="Acme Corp", bank_account=None))
    c = reconcile.check_payment_instructions(inv)
    assert c.result == "PASS"
    assert c.evidence.get("invoice_has_bank_account") is False


def test_payment_instructions_no_resolved_vendor_passes():
    inv = base_invoice(vendor_id=None, vendor_match_method="none",
                       vendor=VendorExtracted(name="XYZ", bank_account="SOMEBANK / 12345"))
    c = reconcile.check_payment_instructions(inv)
    assert c.result == "PASS"


# --- R8 date-sanity extension ---

def test_dates_future_beyond_tolerance_warns(monkeypatch):
    # Force "today" to something we control.
    from src import reconcile as R
    import datetime as _dt
    monkeypatch.setattr(R, "_today", lambda: _dt.date(2026, 8, 1))
    inv = base_invoice(invoice_date="2027-06-01")  # ~10 months in the future
    c = reconcile.check_dates(inv, None)
    assert c.result == "WARN"
    assert "future" in c.reason.lower()


def test_dates_ancient_warns(monkeypatch):
    from src import reconcile as R
    import datetime as _dt
    monkeypatch.setattr(R, "_today", lambda: _dt.date(2026, 8, 1))
    inv = base_invoice(invoice_date="2024-01-01")  # more than a year old
    c = reconcile.check_dates(inv, None)
    assert c.result == "WARN"
    assert "old" in c.reason.lower() or "approval" in c.reason.lower()


def test_dates_within_sanity_still_checks_po_window(monkeypatch):
    from src import reconcile as R
    import datetime as _dt
    monkeypatch.setattr(R, "_today", lambda: _dt.date(2026, 8, 15))
    inv = base_invoice(invoice_date="2026-08-01")
    c = reconcile.check_dates(inv, base_po())
    assert c.result == "PASS"


# --- R9: Tax ---

def test_tax_reasonable_rate_passes():
    inv = base_invoice(subtotal=50000, tax_total=9000)  # 18%
    c = reconcile.check_tax(inv)
    assert c.result == "PASS"


def test_tax_too_high_warns():
    inv = base_invoice(subtotal=50000, tax_total=20000)  # 40%
    c = reconcile.check_tax(inv)
    assert c.result == "WARN"


def test_tax_negative_warns():
    inv = base_invoice(subtotal=0)
    c = reconcile.check_tax(inv)
    assert c.result == "WARN"


# --- Extraction prompt coverage (regression: every schema field must be asked for) ---

def test_extract_prompt_covers_every_vendor_field():
    """A schema field with no prompt guidance is a silent hole (that's how bank_account
    was missed originally, causing OpenAI to never return it and R10 to silently pass).
    Every field on VendorExtracted must appear in the prompt template."""
    from src.extract import EXTRACT_PROMPT_TEMPLATE
    from src.schemas import VendorExtracted
    for field in VendorExtracted.model_fields:
        assert field in EXTRACT_PROMPT_TEMPLATE, (
            f"VendorExtracted.{field} is not referenced in EXTRACT_PROMPT_TEMPLATE. "
            f"The LLM won't know to extract it — add it to the prompt schema block."
        )


def test_extract_prompt_flags_bank_account_as_fraud_critical():
    """The prompt should explicitly mark bank_account as fraud-critical so the model
    doesn't quietly skip it on invoices where the field is optional in appearance."""
    from src.extract import EXTRACT_PROMPT_TEMPLATE, SYSTEM_PROMPT
    combined = (EXTRACT_PROMPT_TEMPLATE + SYSTEM_PROMPT).lower()
    assert "bec" in combined or "business email compromise" in combined or "fraud" in combined


# --- Provider abstraction (verifies no anthropic-hardcoding leaks through) ---

def test_active_provider_and_env_key_read_from_config():
    """Whatever provider is in config, that's what active_provider_name() returns — no fallback."""
    from src.llm import active_provider_name, active_env_key
    from src.config import load_config
    load_config.cache_clear()
    cfg = load_config()
    provider_in_config = cfg["llm"]["provider"]
    assert active_provider_name() == provider_in_config
    # env key matches whichever backend is configured
    if provider_in_config == "anthropic":
        assert active_env_key() == "ANTHROPIC_API_KEY"
    elif provider_in_config == "openai":
        assert active_env_key() == "OPENAI_API_KEY"


def test_missing_provider_fails_loudly():
    """If llm.provider is deleted, no hardcoded fallback picks a provider for you."""
    from src.llm import active_provider_name
    from src.config import load_config, ConfigError
    load_config.cache_clear()
    cfg = load_config()
    original = cfg["llm"].pop("provider", None)
    try:
        try:
            active_provider_name()
            assert False, "expected ConfigError"
        except ConfigError as e:
            assert "llm.provider" in str(e)
            assert "data/config.json" in str(e)
    finally:
        if original is not None:
            cfg["llm"]["provider"] = original


def test_switching_provider_swaps_env_key_and_models(monkeypatch, tmp_path):
    """Full provider swap: env-key message, model IDs, and backend selection all follow config."""
    import json
    from src import config as C
    from src import llm as L

    # Point config loader at a temp file
    fake_data = tmp_path / "data"
    fake_data.mkdir()
    original_config = json.load(open(C.DATA_DIR / "config.json"))
    original_config["llm"]["provider"] = "openai"
    (fake_data / "config.json").write_text(json.dumps(original_config))

    monkeypatch.setattr(C, "DATA_DIR", fake_data)
    C.load_config.cache_clear()

    try:
        assert L.active_provider_name() == "openai"
        assert L.active_env_key() == "OPENAI_API_KEY"
        assert C.resolve_model("extract") == "gpt-4o"
        assert C.resolve_model("lineitem") == "gpt-4o-mini"
    finally:
        C.load_config.cache_clear()


def test_unknown_provider_gives_actionable_error():
    """A typo in llm.provider should fail loudly with a specific message, not silently pick anthropic."""
    from src.llm import _make_backend, LLMUnavailable
    from src import config as C
    C.load_config.cache_clear()
    cfg = C.load_config()
    original = cfg["llm"]["provider"]
    cfg["llm"]["provider"] = "some-typo"
    try:
        try:
            _make_backend()
            assert False, "expected LLMUnavailable"
        except LLMUnavailable as e:
            assert "some-typo" in str(e)
            assert "Available:" in str(e)
    finally:
        cfg["llm"]["provider"] = original


# --- Retrieval integration (uses real seed data) ---

def test_retrieval_exact_po_reference():
    inv = base_invoice(po_references=["PO-10001"])
    ret = retrieve_candidates(inv)
    assert ret.match_type == "exact_ref"
    assert ret.matched_po == "PO-10001"


def test_retrieval_ambiguous_partial_po_reference():
    # Amount doesn't cleanly match any of the three "482" POs so no candidate
    # dominates the score. This is the demo's Ambiguous-PO edge case.
    inv = base_invoice(po_references=["482"], grand_total=30000, subtotal=25423, tax_total=4577)
    ret = retrieve_candidates(inv)
    assert ret.match_type == "ambiguous"
    assert len(ret.candidates) >= 2


def test_retrieval_partial_ref_amount_dominates():
    # Same partial ref, but this time invoice total matches one PO exactly.
    # Defensible auto-match — score dominates the others.
    inv = base_invoice(po_references=["482"], grand_total=48000, subtotal=40678, tax_total=7322)
    ret = retrieve_candidates(inv)
    assert ret.match_type == "score_dominated"
    assert ret.matched_po == "PO-4821"


def test_retrieval_no_reference_no_match_when_amount_off():
    inv = base_invoice(po_references=[], vendor_id="V-042", grand_total=999999)
    ret = retrieve_candidates(inv)
    assert ret.matched_po is None
