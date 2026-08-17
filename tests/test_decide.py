"""Decision policy tests. Fully deterministic, no LLM or filesystem state."""

from __future__ import annotations

import pytest

from src.schemas import CheckResult
from src.decide import decide


def make_check(name: str, result: str, reason: str = "", reject_worthy: bool = False) -> CheckResult:
    return CheckResult(name=name, result=result, reason=reason or f"{name} {result}", reject_worthy=reject_worthy)


def all_pass_checks() -> dict[str, CheckResult]:
    names = ["vendor", "po", "currency", "amount", "duplicate", "line_items", "required_fields", "dates", "tax"]
    return {n: make_check(n, "PASS") for n in names}


def test_all_pass_gives_approve():
    checks = all_pass_checks()
    decision, reasons, action = decide(checks)
    assert decision == "APPROVE"
    # Summary line + one line per PASS check.
    assert len(reasons) == 10
    assert reasons[0] == "All checks passed within tolerance."
    assert "auto-approved" in action.lower()


def test_single_warn_gives_review():
    checks = all_pass_checks()
    checks["amount"] = make_check("amount", "WARN", "over tolerance")
    decision, reasons, _ = decide(checks)
    assert decision == "REVIEW"
    assert reasons[0] == "over tolerance"


def test_reject_worthy_duplicate_gives_reject():
    checks = all_pass_checks()
    checks["duplicate"] = make_check("duplicate", "FAIL", "exact dup", reject_worthy=True)
    decision, reasons, action = decide(checks)
    assert decision == "REJECT"
    assert "exact dup" in reasons
    assert "auto-rejected" in action.lower()


def test_reject_worthy_vendor_gives_reject():
    checks = all_pass_checks()
    checks["vendor"] = make_check("vendor", "FAIL", "unknown vendor", reject_worthy=True)
    decision, _, action = decide(checks)
    assert decision == "REJECT"
    assert "approved" in action.lower()


def test_non_reject_worthy_fail_still_review():
    checks = all_pass_checks()
    checks["tax"] = make_check("tax", "FAIL", "tax fail", reject_worthy=False)
    decision, _, _ = decide(checks)
    assert decision == "REVIEW"


def test_multiple_warns_all_surfaced():
    checks = all_pass_checks()
    checks["amount"] = make_check("amount", "WARN", "amount over")
    checks["line_items"] = make_check("line_items", "WARN", "line missing")
    checks["dates"] = make_check("dates", "WARN", "date off")
    decision, reasons, _ = decide(checks)
    assert decision == "REVIEW"
    assert "amount over" in reasons
    assert "line missing" in reasons
    assert "date off" in reasons


def test_reject_worthy_dominates_over_warns():
    checks = all_pass_checks()
    checks["vendor"] = make_check("vendor", "FAIL", "unknown vendor", reject_worthy=True)
    checks["amount"] = make_check("amount", "WARN", "amount over")
    decision, reasons, _ = decide(checks)
    assert decision == "REJECT"
    assert reasons[0] == "unknown vendor"


def test_review_reasons_ordered_fail_before_warn():
    checks = all_pass_checks()
    checks["tax"] = make_check("tax", "WARN", "tax warn")
    checks["po"] = make_check("po", "FAIL", "po fail", reject_worthy=False)
    decision, reasons, _ = decide(checks)
    assert decision == "REVIEW"
    assert reasons.index("po fail") < reasons.index("tax warn")


def test_review_action_from_po_check_uses_candidates():
    checks = all_pass_checks()
    checks["po"] = CheckResult(
        name="po", result="WARN", reason="ambiguous",
        evidence={"candidates": [{"po_number": "PO-4821"}, {"po_number": "PO-4827"}]},
    )
    _, _, action = decide(checks)
    assert "PO-4821" in action and "PO-4827" in action


def test_review_action_from_line_items_mentions_first_unmatched():
    checks = all_pass_checks()
    checks["line_items"] = CheckResult(
        name="line_items", result="WARN", reason="unmatched",
        evidence={"unmatched": [{"description": "Ergonomic mouse pad"}]},
    )
    _, _, action = decide(checks)
    assert "Ergonomic mouse pad" in action


def test_review_action_from_duplicate_check():
    checks = all_pass_checks()
    checks["duplicate"] = CheckResult(
        name="duplicate", result="WARN", reason="near dup",
        evidence={"prior_run_id": "run_x"},
    )
    _, _, action = decide(checks)
    assert "resubmission" in action.lower() or "prior" in action.lower()


def test_review_action_for_tax_id_mismatch_gives_bec_guidance():
    """Tax-ID mismatch is the same threat class as bank mismatch — same specific defence."""
    checks = all_pass_checks()
    checks["vendor"] = CheckResult(
        name="vendor", result="WARN", reason="tax id differs",
        evidence={"invoice_tax_id": "AAACA1234C", "master_tax_id": "AAACA1234B"},
    )
    _, _, action = decide(checks)
    assert "phone" in action.lower()
    assert "known phone" in action.lower() or "bec" in action.lower()
    assert "do not reply" in action.lower() or "not from" in action.lower()


def test_review_action_for_bank_mismatch_gives_bec_guidance():
    checks = all_pass_checks()
    checks["payment_instructions"] = CheckResult(
        name="payment_instructions", result="WARN", reason="bank differs",
        evidence={"invoice_bank_account": "HDFC9999999 / 00000000000000",
                  "master_bank_account": "HDFC0001234 / 50100234567890"},
    )
    _, _, action = decide(checks)
    assert "phone" in action.lower()
    assert "bec" in action.lower() or "do not reply" in action.lower()


def test_review_action_for_fuzzy_name_warn_stays_generic():
    """Fuzzy-name-only warn is usually OCR drift, not fraud — keep the generic guidance."""
    checks = all_pass_checks()
    checks["vendor"] = CheckResult(
        name="vendor", result="WARN", reason="fuzzy 0.75",
        evidence={"fuzzy_score": 0.75, "match_method": "fuzzy"},
    )
    _, _, action = decide(checks)
    assert "identity" in action.lower()


def test_currency_warn_alone_gives_review():
    checks = all_pass_checks()
    checks["currency"] = make_check("currency", "WARN", "currency mismatch")
    decision, _, action = decide(checks)
    assert decision == "REVIEW"
    assert "fx" in action.lower() or "currency" in action.lower()


def test_reject_worthy_ordering_duplicate_beats_vendor():
    """Both reject-worthy — duplicate is first in CHECK_ORDER so it should lead."""
    checks = all_pass_checks()
    checks["duplicate"] = make_check("duplicate", "FAIL", "exact dup", reject_worthy=True)
    checks["vendor"] = make_check("vendor", "FAIL", "unknown vendor", reject_worthy=True)
    decision, reasons, action = decide(checks)
    assert decision == "REJECT"
    assert reasons[0] == "exact dup"
    assert "auto-rejected" in action.lower()


def test_only_pass_reasons_returned_on_approve():
    checks = all_pass_checks()
    decision, reasons, _ = decide(checks)
    assert decision == "APPROVE"
    # First entry is the summary, the rest are the individual PASS reasons.
    assert reasons[0] == "All checks passed within tolerance."
    assert all("PASS" in r for r in reasons[1:])


def test_required_fields_warn_gives_review():
    checks = all_pass_checks()
    checks["required_fields"] = make_check("required_fields", "WARN", "missing field")
    decision, _, action = decide(checks)
    assert decision == "REVIEW"
    assert "supply" in action.lower() or "missing" in action.lower()
