"""Add project root to sys.path so tests can `from src.foo import bar`."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _reset_demo_state():
    """Reset pos_live.json + hashes + prior invoices before every test.

    Prevents cross-file test pollution: a test in test_golden.py that mutates
    pos_live.json won't leak into test_reconcile.py's PO-retrieval scoring.
    """
    from reset_demo import reset
    reset()
    yield
