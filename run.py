"""CLI entry point.

Usage:
    python run.py path/to/invoice.pdf
    python run.py inbox/                # process every .pdf in the folder
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.pipeline import process_file
from src.explain import render_report, render_summary
from src.config import INBOX_DIR, REPORTS_DIR


DECISION_COLOR = {
    "APPROVE": "\033[32m",   # green
    "REVIEW":  "\033[33m",   # yellow
    "REJECT":  "\033[31m",   # red
    "PENDING": "\033[90m",
}
RESET = "\033[0m"


def _colored(decision: str) -> str:
    return f"{DECISION_COLOR.get(decision, '')}{decision:<7}{RESET}"


def _iter_pdfs(target: Path) -> list[Path]:
    if target.is_file():
        return [target] if target.suffix.lower() == ".pdf" else []
    return sorted(p for p in target.glob("*.pdf") if p.is_file())


def main() -> int:
    parser = argparse.ArgumentParser(description="Invoice processing pipeline")
    parser.add_argument("path", nargs="?", default=str(INBOX_DIR),
                        help="Path to a PDF or a folder of PDFs (default: inbox/)")
    parser.add_argument("--no-move", action="store_true",
                        help="Keep source PDFs in place instead of moving them into processed/. "
                             "Use this when running against tests/fixtures/ so repeated demos work.")
    args = parser.parse_args()

    move_files = not args.no_move

    target = Path(args.path).resolve()
    if not target.exists():
        print(f"Path not found: {target}", file=sys.stderr)
        return 2

    files = _iter_pdfs(target)
    if not files:
        print(f"No PDFs found under {target}")
        return 0

    print(f"Processing {len(files)} file(s) from {target}\n")

    run_records = []
    for pdf in files:
        rr = process_file(pdf, move_files=move_files)
        primary = (rr.decision_reasons[0] if rr.decision_reasons else "")[:80]
        print(f"  {_colored(rr.decision)}  {pdf.name}  →  {primary}")
        try:
            render_report(rr)
        except Exception as e:
            print(f"    (report render failed: {e})")
        run_records.append(rr)

    try:
        render_summary(run_records)
        summary_path = REPORTS_DIR / "summary.html"
        print(f"\nSummary: {summary_path}")
    except Exception as e:
        print(f"\n(summary render failed: {e})")

    counts = {"APPROVE": 0, "REVIEW": 0, "REJECT": 0}
    for rr in run_records:
        counts[rr.decision] = counts.get(rr.decision, 0) + 1
    print(f"Totals: APPROVE={counts.get('APPROVE', 0)}  REVIEW={counts.get('REVIEW', 0)}  REJECT={counts.get('REJECT', 0)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
