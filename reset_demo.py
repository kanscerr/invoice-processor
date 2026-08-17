"""Reset the demo state so a run is reproducible.

Always wipes (runtime state):
- runs/
- reports/
- processed/ (and its subdirs failed/, duplicate/, needs_ocr/)
- data/pos_live.json          (regenerated from pos_seed.json)
- data/processed_hashes.json  (emptied)
- data/prior_invoices.json    (emptied)

With --wipe-cache also wipes:
- tests/fixtures/extracted_cache/*.json

Use --wipe-cache when you want the next `python run.py` (or the next web upload)
to hit the LLM live for every fixture rather than serving cached extractions.
Requires an API key exported before the next run — otherwise fixtures route to
REVIEW with the "LLM unavailable" reason.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
EXTRACTED_CACHE = ROOT / "tests" / "fixtures" / "extracted_cache"


def wipe_dir(path: Path, keep_subdirs: list[str] | None = None) -> None:
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        return
    for child in path.iterdir():
        if keep_subdirs and child.name in keep_subdirs:
            wipe_dir(child)
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def reset(wipe_cache: bool = False) -> None:
    wipe_dir(ROOT / "runs")
    wipe_dir(ROOT / "reports")
    wipe_dir(ROOT / "processed", keep_subdirs=["failed", "duplicate", "needs_ocr"])
    (ROOT / "processed" / "failed").mkdir(parents=True, exist_ok=True)
    (ROOT / "processed" / "duplicate").mkdir(parents=True, exist_ok=True)
    (ROOT / "processed" / "needs_ocr").mkdir(parents=True, exist_ok=True)

    seed = DATA / "pos_seed.json"
    live = DATA / "pos_live.json"
    if seed.exists():
        shutil.copyfile(seed, live)

    (DATA / "processed_hashes.json").write_text("{}\n")
    (DATA / "prior_invoices.json").write_text(json.dumps({"prior_invoices": []}, indent=2) + "\n")

    cache_wiped = 0
    if wipe_cache and EXTRACTED_CACHE.exists():
        for f in EXTRACTED_CACHE.glob("*.json"):
            f.unlink()
            cache_wiped += 1

    print("Demo state reset:")
    print(f"  runs/           cleared")
    print(f"  reports/        cleared")
    print(f"  processed/      cleared (failed/, duplicate/, needs_ocr/ preserved as empty dirs)")
    print(f"  pos_live.json   restored from pos_seed.json")
    print(f"  processed_hashes.json cleared")
    print(f"  prior_invoices.json    cleared")
    if wipe_cache:
        print(f"  extracted_cache/  {cache_wiped} cached extractions cleared "
              f"— next processing will call the LLM live for every PDF (API key required)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--wipe-cache", action="store_true",
        help="Also delete tests/fixtures/extracted_cache/. Use this when you want "
             "the next processing run to hit the LLM live for every fixture instead "
             "of serving pre-cached extractions. Requires an API key.",
    )
    args = parser.parse_args()
    reset(wipe_cache=args.wipe_cache)
