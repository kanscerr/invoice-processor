"""Ingest stage: validate file, dedup by SHA256, extract text, init run record.

Returns an IngestResult that the pipeline uses to decide whether to continue,
short-circuit to a file-level dedup rejection, or short-circuit to a scanned-PDF
review.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pdfplumber

from typing import Literal

from .schemas import RunRecord, StageStatus, CheckResult
from .config import (
    PROCESSED_DIR, RUNS_DIR,
    load_processed_hashes, save_processed_hashes,
    vision_enabled,
)


def _load_prior_summary(prior_run_id: str) -> tuple[str, Optional[str]]:
    """Return (prior_decision, prior_invoice_number) for the file-level dup message."""
    path = RUNS_DIR / f"{prior_run_id}.json"
    if not path.exists():
        return "UNKNOWN", None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return "UNKNOWN", None
    inv_num = None
    ei = data.get("extracted_invoice")
    if isinstance(ei, dict):
        inv_num = ei.get("invoice_number")
    return data.get("decision", "UNKNOWN"), inv_num


PDF_MAGIC = b"%PDF-"


@dataclass
class IngestResult:
    ok: bool                 # True → proceed to Extract
    run_record: RunRecord    # Always populated (audit trail even for failures)
    text: Optional[str] = None
    short_circuit_decision: Optional[str] = None   # "REJECT" (file dupe) or "REVIEW" (scanned)
    short_circuit_reason: Optional[str] = None
    # When set, tells the pipeline how to run extract (default is text).
    extraction_hint: Optional[Literal["vision"]] = None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_run_id(path: Path, sha: str) -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return f"run_{ts}_{sha[:8]}"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_run_record(path: Path, sha: str) -> RunRecord:
    return RunRecord(
        run_id=_make_run_id(path, sha),
        invoice_file=path.name,
        sha256=sha,
        ingested_at=_now_iso(),
    )


def _move_to(path: Path, target_dir: Path, run_id: str) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / f"{run_id}-{path.name}"
    try:
        shutil.move(str(path), str(dest))
    except Exception:
        # Best-effort — if the source is a fixture and we can't move it, copy instead.
        try:
            shutil.copy2(str(path), str(dest))
        except Exception:
            pass


def ingest_file(path: Path, *, move_files: bool = True) -> IngestResult:
    """Run the ingest stage on a single PDF path.

    move_files=False keeps the source PDF in place — useful for tests and for
    running the pipeline against a fixed fixture directory.
    """
    # Step 1: existence + magic bytes.
    if not path.exists():
        rr = RunRecord(
            run_id=f"failed_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}",
            invoice_file=path.name,
            sha256="",
            ingested_at=_now_iso(),
            stages={"ingest": StageStatus(status="failed", error="file not found")},
            decision="REJECT",
            decision_reasons=[f"File not found: {path}"],
            recommended_action="Confirm file path.",
        )
        return IngestResult(ok=False, run_record=rr, short_circuit_decision="REJECT", short_circuit_reason="file not found")

    try:
        with open(path, "rb") as f:
            header = f.read(len(PDF_MAGIC))
    except Exception as e:
        rr = RunRecord(
            run_id=f"failed_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}",
            invoice_file=path.name, sha256="", ingested_at=_now_iso(),
            stages={"ingest": StageStatus(status="failed", error=f"read error: {e}")},
            decision="REJECT",
            decision_reasons=[f"Could not read {path.name}: {e}"],
        )
        return IngestResult(ok=False, run_record=rr, short_circuit_decision="REJECT", short_circuit_reason=str(e))

    if not header.startswith(PDF_MAGIC):
        sha = _sha256(path)
        run_id = _make_run_id(path, sha)
        rr = RunRecord(
            run_id=run_id, invoice_file=path.name, sha256=sha, ingested_at=_now_iso(),
            stages={"ingest": StageStatus(status="failed", error="not a valid PDF (magic bytes)")},
            decision="REJECT",
            decision_reasons=[f"{path.name} does not have a valid PDF header."],
            recommended_action="Confirm the file is a PDF and re-upload.",
        )
        if move_files:
            _move_to(path, PROCESSED_DIR / "failed", run_id)
        return IngestResult(ok=False, run_record=rr, short_circuit_decision="REJECT", short_circuit_reason="not a valid PDF")

    # Step 2: file-level dedup by content hash.
    sha = _sha256(path)
    hashes = load_processed_hashes()
    if sha in hashes:
        run_id = _make_run_id(path, sha)
        prior_run_id = hashes[sha]
        prior_decision, prior_invoice_number = _load_prior_summary(prior_run_id)
        action_by_decision = {
            "APPROVE": "No action — the invoice was already approved and paid. If the vendor is chasing status, share the payment reference from the prior run.",
            "REVIEW": "No action — the file is already in the reviewer queue. Point the vendor to the prior run's reviewer for status.",
            "REJECT": "The file matches a previously rejected invoice. If the vendor has genuinely corrected the underlying issue, ask them to send a NEW PDF (different content) — a byte-identical resend cannot pass this gate.",
            "UNKNOWN": "Prior run record not found. Manual investigation.",
        }
        rr = RunRecord(
            run_id=run_id, invoice_file=path.name, sha256=sha, ingested_at=_now_iso(),
            stages={"ingest": StageStatus(status="ok")},
            decision="REJECT",
            decision_reasons=[
                f"File-level duplicate: this exact PDF was already processed as {prior_run_id} (prior decision: {prior_decision})."
            ],
            recommended_action=action_by_decision.get(prior_decision, action_by_decision["UNKNOWN"]),
            checks={
                "file_dedup": CheckResult(
                    name="file_dedup",
                    result="FAIL",
                    reason=(
                        f"Byte-identical to prior run {prior_run_id}"
                        + (f" (invoice {prior_invoice_number})" if prior_invoice_number else "")
                        + f" — prior decision was {prior_decision}."
                    ),
                    evidence={
                        "prior_run_id": prior_run_id,
                        "prior_decision": prior_decision,
                        "prior_invoice_number": prior_invoice_number,
                        "sha256_prefix": sha[:16],
                    },
                    reject_worthy=True,
                )
            },
        )
        if move_files:
            _move_to(path, PROCESSED_DIR / "duplicate", run_id)
        return IngestResult(ok=False, run_record=rr, short_circuit_decision="REJECT", short_circuit_reason="file-level dedup")

    # Step 3: text extraction.
    text = ""
    try:
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                extracted = page.extract_text() or ""
                text += extracted + "\n"
    except Exception as e:
        run_id = _make_run_id(path, sha)
        rr = RunRecord(
            run_id=run_id, invoice_file=path.name, sha256=sha, ingested_at=_now_iso(),
            stages={"ingest": StageStatus(status="failed", error=f"pdf parse error: {e}")},
            decision="REVIEW",
            decision_reasons=[f"PDF parse error: {e}. Cannot extract text."],
            recommended_action="Manually re-issue the invoice or inspect the file.",
        )
        if move_files:
            _move_to(path, PROCESSED_DIR / "failed", run_id)
        return IngestResult(ok=False, run_record=rr, short_circuit_decision="REVIEW", short_circuit_reason=str(e))

    if not text.strip():
        # Scanned image PDF. Two branches:
        #  A) llm.vision_enabled = true (default): mark for the pipeline's vision
        #     branch and continue. Do NOT record hash or archive here — that
        #     happens at the end of the full pipeline run, alongside the text
        #     path. Otherwise an extract failure would leave the hash recorded
        #     with no successful run to point to.
        #  B) llm.vision_enabled = false: keep the original v1 behaviour —
        #     short-circuit to REVIEW, record hash, archive to needs_ocr/.
        if vision_enabled():
            rr = _new_run_record(path, sha)
            rr.stages["ingest"] = StageStatus(status="ok")
            return IngestResult(
                ok=True, run_record=rr, text=None, extraction_hint="vision",
            )

        run_id = _make_run_id(path, sha)
        rr = RunRecord(
            run_id=run_id, invoice_file=path.name, sha256=sha, ingested_at=_now_iso(),
            stages={"ingest": StageStatus(status="ok"), "extract": StageStatus(status="skipped", error="no text layer")},
            decision="REVIEW",
            decision_reasons=[
                f"{path.name} has no extractable text — likely a scanned image. OCR is disabled (llm.vision_enabled=false)."
            ],
            recommended_action=(
                "Set llm.vision_enabled=true in data/config.json to auto-OCR via the "
                "configured LLM provider, or process this scan manually. When re-enabling, "
                "move this file from processed/needs_ocr/ back to inbox/ to re-process."
            ),
        )
        hashes[sha] = run_id
        save_processed_hashes(hashes)
        if move_files:
            _move_to(path, PROCESSED_DIR / "needs_ocr", run_id)
        return IngestResult(ok=False, run_record=rr, short_circuit_decision="REVIEW", short_circuit_reason="scanned PDF")

    # Step 4: initialise run record.
    rr = _new_run_record(path, sha)
    rr.stages["ingest"] = StageStatus(status="ok")
    return IngestResult(ok=True, run_record=rr, text=text)


def record_hash(sha: str, run_id: str) -> None:
    hashes = load_processed_hashes()
    hashes[sha] = run_id
    save_processed_hashes(hashes)


def write_run_record(rr: RunRecord) -> Path:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNS_DIR / f"{rr.run_id}.json"
    path.write_text(rr.model_dump_json(indent=2))
    return path


def archive_processed(source_path: Path, run_id: str) -> Path:
    """Move the PDF into processed/. Returns the archived path (or source if move failed)."""
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    dest = PROCESSED_DIR / f"{run_id}-{source_path.name}"
    _move_to(source_path, PROCESSED_DIR, run_id)
    return dest if dest.exists() else source_path
