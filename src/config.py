"""Config and seed-data loaders. Everything reads through here."""

from __future__ import annotations

import json
from pathlib import Path
from functools import lru_cache

from .schemas import PurchaseOrder, Vendor


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RUNS_DIR = ROOT / "runs"
REPORTS_DIR = ROOT / "reports"
INBOX_DIR = ROOT / "inbox"
PROCESSED_DIR = ROOT / "processed"
FIXTURES_DIR = ROOT / "tests" / "fixtures"
EXTRACTED_CACHE_DIR = FIXTURES_DIR / "extracted_cache"


@lru_cache(maxsize=1)
def load_config() -> dict:
    with open(DATA_DIR / "config.json") as f:
        return json.load(f)


class ConfigError(ValueError):
    """Raised when data/config.json is missing a required field."""


def get_provider() -> str:
    """Read the active provider name from config. Fails loudly if not set.

    Single source of truth — no hardcoded provider default anywhere in the code.
    If someone deletes llm.provider from config, this is where they find out,
    with a specific error pointing at the exact field to set.
    """
    llm = load_config().get("llm", {})
    provider = llm.get("provider")
    if not provider:
        raise ConfigError(
            "llm.provider is not set in data/config.json. "
            "Set it to one of the registered provider names (see src/llm.py PROVIDERS)."
        )
    return provider


def resolve_model(stage: str) -> str:
    """Return the configured model ID for a pipeline stage under the active provider.

    Special case: the vision stage falls back to the extract stage's model when no
    vision-specific model is set — both providers' default extract models (Claude
    Sonnet 5, GPT-4o) are vision-capable, so this is a sensible fallback.
    """
    provider = get_provider()
    llm = load_config().get("llm", {})
    providers = llm.get("providers", {})
    prov_block = providers.get(provider, {})
    key = f"model_{stage}"
    if key in prov_block:
        return prov_block[key]
    if stage == "vision" and "model_extract" in prov_block:
        return prov_block["model_extract"]
    raise ConfigError(
        f"No model configured for stage '{stage}' under provider '{provider}'. "
        f"Set llm.providers.{provider}.model_{stage} in data/config.json."
    )


def vision_enabled() -> bool:
    """Whether OCR-via-LLM-vision is enabled for scanned PDFs. Defaults True."""
    return bool(load_config().get("llm", {}).get("vision_enabled", True))


def load_vendors() -> list[Vendor]:
    with open(DATA_DIR / "vendors.json") as f:
        raw = json.load(f)
    return [Vendor(**v) for v in raw["vendors"]]


def load_pos_live() -> list[PurchaseOrder]:
    path = DATA_DIR / "pos_live.json"
    if not path.exists():
        # Fall back to seed if live has not been initialised yet.
        path = DATA_DIR / "pos_seed.json"
    with open(path) as f:
        raw = json.load(f)
    return [PurchaseOrder(**p) for p in raw["purchase_orders"]]


def save_pos_live(pos: list[PurchaseOrder]) -> None:
    path = DATA_DIR / "pos_live.json"
    payload = {"purchase_orders": [p.model_dump() for p in pos]}
    with open(path, "w") as f:
        json.dump(payload, f, indent=2)


def load_processed_hashes() -> dict[str, str]:
    """{sha256: run_id} of every file we have ever ingested."""
    path = DATA_DIR / "processed_hashes.json"
    if not path.exists():
        return {}
    with open(path) as f:
        return json.load(f)


def save_processed_hashes(hashes: dict[str, str]) -> None:
    path = DATA_DIR / "processed_hashes.json"
    with open(path, "w") as f:
        json.dump(hashes, f, indent=2)


def load_prior_invoices() -> list[dict]:
    """Approved-invoice index for R5 duplicate detection."""
    path = DATA_DIR / "prior_invoices.json"
    if not path.exists():
        return []
    with open(path) as f:
        return json.load(f).get("prior_invoices", [])


def save_prior_invoices(prior: list[dict]) -> None:
    path = DATA_DIR / "prior_invoices.json"
    with open(path, "w") as f:
        json.dump({"prior_invoices": prior}, f, indent=2)
