"""FastAPI web UI on top of the invoice-processing pipeline.

Provides:
- GET /             — dashboard: list of all runs, filter chips, upload button
- POST /upload      — accept a PDF, kick off process_file in a background thread
- GET  /runs/{id}   — detail view (rendered from the RunRecord audit trail)
- GET  /runs/{id}/live    — page that subscribes to the SSE endpoint for a live run
- GET  /runs/{id}/stream  — Server-Sent Events streaming stage completions in real time

The pipeline itself is unchanged — the web layer is a thin producer/consumer over
the on_stage callback we added to `pipeline.process_file`. That keeps the CLI and
the tests fully unaffected.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sse_starlette.sse import EventSourceResponse

from src.pipeline import process_file
from src.explain import render_report, render_summary
from src.config import (
    RUNS_DIR, REPORTS_DIR, INBOX_DIR, PROCESSED_DIR, ROOT, FIXTURES_DIR,
)


HERE = Path(__file__).resolve().parent
TEMPLATES_DIR = HERE / "templates"
STATIC_DIR = HERE / "static"

app = FastAPI(title="Invoice Processing")

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


# ---------- in-memory event bus for live runs ----------

# Map: run_id → Queue of stage events. Populated by the pipeline's on_stage
# callback (running in a worker thread), drained by the /stream SSE endpoint.
_run_queues: dict[str, Queue] = {}

# Set of currently-processing run_ids. Distinct from _run_queues because a
# queue can outlive its worker (client not yet connected to SSE) or die before
# the worker finishes (client disconnected). This set tracks actual pipeline
# work — reliably incremented at worker spawn, decremented in worker's finally.
_active_workers: set[str] = set()
_workers_lock = threading.Lock()


def _register_worker(run_id: str) -> None:
    with _workers_lock:
        _active_workers.add(run_id)


def _release_worker(run_id: str) -> None:
    with _workers_lock:
        _active_workers.discard(run_id)


def _active_worker_count() -> int:
    with _workers_lock:
        return len(_active_workers)


def _make_callback(queue: Queue):
    """Return an on_stage callback that pushes structured events to the queue."""
    def _cb(stage_name: str, status: str, duration_ms: Optional[float], extra: dict) -> None:
        queue.put({
            "type": "stage",
            "stage": stage_name,
            "status": status,
            "duration_ms": duration_ms,
            "extra": extra,
            "ts": time.time(),
        })
    return _cb


# ---------- helpers ----------

DECISION_CLASS = {"APPROVE": "approve", "REVIEW": "review", "REJECT": "reject", "PENDING": "pending"}


def _load_all_runs() -> list[dict]:
    """Enumerate every run record on disk, newest first."""
    if not RUNS_DIR.exists():
        return []
    rows = []
    for p in sorted(RUNS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        inv = d.get("extracted_invoice") or {}
        rows.append({
            "run_id": d.get("run_id", p.stem),
            "invoice_file": d.get("invoice_file", "?"),
            "vendor": (inv.get("vendor") or {}).get("name", "—"),
            "amount": f"{inv.get('grand_total', 0):,.2f}" if inv.get("grand_total") else "—",
            "currency": inv.get("currency", ""),
            "decision": d.get("decision", "PENDING"),
            "decision_class": DECISION_CLASS.get(d.get("decision", "PENDING"), "pending"),
            "primary_reason": (d.get("decision_reasons") or [""])[0][:200],
            "ingested_at": d.get("ingested_at", ""),
            "extraction_method": d.get("extraction_method"),
        })
    return rows


def _load_run(run_id: str) -> Optional[dict]:
    p = RUNS_DIR / f"{run_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _decision_counts(rows: list[dict]) -> dict:
    counts = {"APPROVE": 0, "REVIEW": 0, "REJECT": 0}
    for r in rows:
        d = r.get("decision", "PENDING")
        if d in counts:
            counts[d] += 1
    return counts


# ---------- routes: static + dashboard ----------

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Report templates render relative-path links to the source PDFs. When opened
# as file:// the browser resolves them against the filesystem; when served via
# FastAPI those same paths need HTTP routes. Mount the two directories that
# reports can link into: the shipped fixtures (for CLI-processed runs) and the
# processed archive (for web-uploaded runs).
if FIXTURES_DIR.exists():
    app.mount("/tests/fixtures", StaticFiles(directory=str(FIXTURES_DIR)), name="fixtures")
if PROCESSED_DIR.exists():
    app.mount("/processed", StaticFiles(directory=str(PROCESSED_DIR)), name="processed")


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, decision: Optional[str] = None):
    rows = _load_all_runs()
    if decision and decision.upper() in ("APPROVE", "REVIEW", "REJECT"):
        rows = [r for r in rows if r["decision"] == decision.upper()]
    counts = _decision_counts(_load_all_runs())
    active_uploads = _active_worker_count()
    tpl = _env.get_template("dashboard.html.j2")
    html = tpl.render(rows=rows, counts=counts, total=sum(counts.values()),
                      active_filter=(decision or "ALL").upper(),
                      active_uploads=active_uploads)
    return HTMLResponse(html)


# ---------- routes: upload + live run ----------

@app.post("/upload")
async def upload(file: UploadFile = File(...)):
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are accepted.")
    # Uploads are LLM-first: the reviewer should see real extraction happen.
    # `use_cache=False` means the extract stage calls the LLM up front and only
    # falls back to a cached extraction if the provider is unavailable (no API
    # key, provider down, etc.) — so the demo still works offline.
    use_cache = False

    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_name = file.filename.replace("/", "_")
    dest = INBOX_DIR / f"upload_{ts}_{safe_name}"
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)

    # Reserve a run_id ahead of processing so the client can subscribe to SSE
    # while the pipeline is still running. Uses the same run_id scheme as ingest.
    import hashlib
    sha = hashlib.sha256()
    with open(dest, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha.update(chunk)
    run_id = f"run_{ts}_{sha.hexdigest()[:8]}"

    # Set up the event queue and kick off the pipeline in a worker thread.
    q: Queue = Queue()
    _run_queues[run_id] = q

    _register_worker(run_id)

    def _worker():
        try:
            q.put({"type": "started", "run_id": run_id, "filename": dest.name,
                   "use_cache": use_cache})
            rr = process_file(dest, move_files=True, on_stage=_make_callback(q),
                              use_cache=use_cache)
            # Render the per-invoice HTML report so /runs/{id} can serve it.
            try:
                render_report(rr)
            except Exception:
                pass
            q.put({"type": "done", "run_id": rr.run_id,
                   "decision": rr.decision,
                   "primary_reason": rr.decision_reasons[0] if rr.decision_reasons else "",
                   "final_run_id": rr.run_id})
        except Exception as e:
            q.put({"type": "error", "error": str(e)})
        finally:
            _release_worker(run_id)

    threading.Thread(target=_worker, daemon=True).start()
    return {"run_id": run_id, "live_url": f"/runs/{run_id}/live"}


@app.get("/runs/{run_id}/live", response_class=HTMLResponse)
async def live_run(request: Request, run_id: str):
    tpl = _env.get_template("live_run.html.j2")
    return HTMLResponse(tpl.render(run_id=run_id))


@app.get("/runs/{run_id}/stream")
async def stream(request: Request, run_id: str):
    q = _run_queues.get(run_id)
    if q is None:
        raise HTTPException(status_code=404, detail="No live stream for this run")

    async def event_generator():
        loop = asyncio.get_event_loop()
        deadline = time.time() + 60.0     # per-connection timeout
        while True:
            if await request.is_disconnected():
                break
            try:
                item = await loop.run_in_executor(None, q.get, True, 0.25)
            except Empty:
                item = None
            if item is None:
                if time.time() > deadline:
                    break
                continue
            yield {"event": item.get("type", "message"), "data": json.dumps(item)}
            if item.get("type") in ("done", "error"):
                # Give the client one tick to render, then close the queue.
                await asyncio.sleep(0.1)
                _run_queues.pop(run_id, None)
                break

    return EventSourceResponse(event_generator())


# ---------- routes: run detail ----------

@app.get("/runs/{run_id}", response_class=HTMLResponse)
async def run_detail(run_id: str):
    # If the run has completed and its rendered report exists, serve it directly.
    report_path = REPORTS_DIR / f"{run_id}.html"
    if report_path.exists():
        return FileResponse(report_path)

    rr = _load_run(run_id)
    if rr is None:
        # Might be a live-in-flight run — bounce to the live view.
        if run_id in _run_queues:
            return RedirectResponse(url=f"/runs/{run_id}/live", status_code=302)
        # Neither the report HTML nor the run JSON exists — surface the exact
        # paths we checked so the reviewer knows what's missing.
        run_path = RUNS_DIR / f"{run_id}.json"
        detail = (
            f"Run {run_id} not found. Checked:\n"
            f"  report:  {report_path}  (exists={report_path.exists()})\n"
            f"  run:     {run_path}     (exists={run_path.exists()})\n"
            f"REPORTS_DIR = {REPORTS_DIR}\n"
            f"RUNS_DIR = {RUNS_DIR}"
        )
        raise HTTPException(status_code=404, detail=detail)
    # Fallback: render a minimal HTML wrapping the run JSON if the pretty report is missing.
    return HTMLResponse(
        f"<html><body style='font-family:system-ui;padding:24px'>"
        f"<p>Report HTML was not generated for this run — showing raw audit record.</p>"
        f"<pre>{json.dumps(rr, indent=2)}</pre>"
        f"</body></html>"
    )


@app.get("/runs/{run_id}/pdf")
async def run_pdf(run_id: str):
    """Serve the source PDF for a run (from processed/ archive)."""
    rr = _load_run(run_id)
    if rr and rr.get("pdf_path"):
        p = Path(rr["pdf_path"])
        if p.exists():
            return FileResponse(p, media_type="application/pdf", filename=rr.get("invoice_file"))
    raise HTTPException(status_code=404, detail="PDF not found")


# ---------- routes: JSON API (for advanced usage) ----------

@app.get("/api/runs")
async def api_runs():
    return {"runs": _load_all_runs()}


@app.get("/api/status")
async def api_status():
    """Lightweight polling endpoint for the dashboard's in-flight banner."""
    return {
        "active_uploads": _active_worker_count(),
        "total_runs": len(_load_all_runs()),
    }


@app.get("/api/runs/{run_id}")
async def api_run(run_id: str):
    rr = _load_run(run_id)
    if not rr:
        raise HTTPException(status_code=404)
    return rr


# ---------- CLI entry point (for python -m web.app) ----------

def _main():
    import uvicorn
    uvicorn.run("web.app:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    _main()
