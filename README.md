# Invoice Processing

Automated accounts-payable triage: take a vendor invoice PDF, match it to a purchase order, apply ten business-rule checks, and produce a reasoned decision — **APPROVE**, **REVIEW**, or **REJECT** — with a full audit trail every reviewer can act on.

Design principle: **AI produces structured evidence; deterministic code makes the decision.**

---

## How to run this — start here

### Prerequisites

- **Python 3.11 or higher** — check with `python3 --version`
- **~150 MB free disk** for Python dependencies
- **A modern browser** (Chrome, Arc, Safari, Firefox)

### About AI in this system

**AI (an LLM) does the invoice extraction and semantic line-item matching.** The pipeline is designed to call the model live via Anthropic Claude or OpenAI GPT-4o — that's where the "reading" happens, and it's what makes this work across arbitrary vendor invoice formats.

**For the reviewer's convenience, an API key is optional to run the demo.** The 15 fixture PDFs ship with pre-cached LLM extractions (the JSON the model would have returned), so you can explore the entire pipeline end-to-end without setting up any provider account. Uploading a **new** PDF that isn't in the shipped cache will use the live LLM if a key is set, or fall back to a clear REVIEW state with an actionable error message if not.

To see the LLM extract in real time (adds ~1–3 s of visible latency to the Extract stage during upload), export a key **before** running Step 3:

```bash
export ANTHROPIC_API_KEY=sk-ant-...      # default provider
# — or —
export OPENAI_API_KEY=sk-...             # then set llm.provider="openai" in data/config.json
```

Both providers are supported out of the box. See **LLM provider setup** further down for account-creation steps and cost expectations (roughly $0.02–0.05 per invoice — a few dollars of free credit lasts a long time).

If Python 3.11+ is missing: install from [python.org](https://www.python.org/downloads/) or `brew install python@3.12` on macOS.

### Step 1 — Clone the repo

```bash
git clone <repo-url> invoice-processor
cd invoice-processor
```

Replace `<repo-url>` with the URL you were given (either an HTTPS or SSH GitHub URL). If you already have a local copy of the code (e.g. downloaded as a ZIP), just `cd` into that folder instead.

### Step 2 — Set up the Python environment (one time, ~2 minutes)

```bash
python3 -m venv .venv
source .venv/bin/activate                # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

**What to expect:** pip installs the project dependencies. The `(.venv)` prefix appears in your prompt after activation. When it finishes, `python -c "import fastapi, pydantic, anthropic; print('ok')"` should print `ok`.

### Step 3 — Seed the dashboard with the demo runs

```bash
python reset_demo.py
python run.py tests/fixtures/invoices/ --no-move
```

**What to expect:** 15 lines of colored output, one per fixture invoice, ending with `Totals: APPROVE=6  REVIEW=7  REJECT=2`. This takes about a second and pre-populates the dashboard so you have runs to explore.

### Step 4 — Launch the web UI

```bash
python serve.py
```

**What to expect:** the terminal prints:
```
Starting Invoice Processing web UI at http://127.0.0.1:8000
Ctrl+C to stop.
INFO:     Uvicorn running on http://127.0.0.1:8000
```

### Step 5 — Open the dashboard

Open **http://127.0.0.1:8000** in your browser.

**What to expect:** a dashboard listing the 15 seeded runs with color-coded decision badges (6 green APPROVE, 7 amber REVIEW, 2 red REJECT). At the top: an upload area, filter chips, and totals tiles.

### Step 6 — Explore

- **Click any row** → opens the full audit report for that invoice: decision, per-check verdicts with evidence, extracted fields with source quotes, line-item reconciliation, and links to the source PDF.
- **Filter chips** at the top narrow the list to just Approve, Review, or Reject.
- **Drag any PDF onto the upload area** (or use the *"Upload invoice"* button top-right). Single-file drops redirect to a **live-run view** that animates each of the seven pipeline stages as it executes. Batch drops (multiple files at once) return to the dashboard and appear one by one as they finish.

### Verify tests pass (optional)

```bash
python -m pytest tests/ -q
```

**What to expect:** `79 passed in ~7s`.

### To stop the server

Press `Ctrl+C` in the terminal running `serve.py`. Runs and reports persist across restarts — reopening the browser after starting the server again shows the same history.

### To wipe all runs and start fresh

```bash
python reset_demo.py
```

This clears `runs/`, `reports/`, `processed/`, `data/pos_live.json`, `data/processed_hashes.json`, and `data/prior_invoices.json`. It does not touch the vendor master, PO seed, fixture PDFs, or the extraction cache.

### To force the LLM to run live on every fixture (requires an API key)

```bash
export ANTHROPIC_API_KEY=sk-ant-...       # or OPENAI_API_KEY
python reset_demo.py --wipe-cache         # also clears tests/fixtures/extracted_cache/
python run.py tests/fixtures/invoices/ --no-move
```

**What to expect:** each of the 15 fixtures takes ~1–3 seconds instead of the usual instant reply — you're watching the LLM extract each PDF live. The cache repopulates as extractions succeed, so subsequent runs are fast again. Without `--wipe-cache`, the seeding step reuses the shipped extractions and the LLM is not called during Step 3.

The web upload path (Step 6) always calls the LLM live regardless of cache state, so if you just want to see the LLM in action once, uploading a fresh PDF through the dashboard is enough — no need to wipe the cache for that.

### To regenerate the fixture PDFs from scratch (rarely needed)

The 15 fixture PDFs and their cached extractions are committed to the repo, paired by SHA256. If you ever need to rebuild them (e.g. you edited a factory function in `tests/fixtures/generate_fixtures.py` to change amounts or add a new fixture):

```bash
python tests/fixtures/generate_fixtures.py
```

This regenerates all 15 PDFs plus their cache entries (which are authored from the factory's own metadata — no LLM call needed). Both files change together, so the SHA-matched cache remains valid. Existing test assertions continue to hold as long as decisions and primary reasons don't change.

The reviewer should almost never need to run this — the shipped repo is already generated.

---

## What's in the web UI

**Dashboard** (`/`) — every processed invoice with time, filename, vendor, amount, decision badge, and one-sentence primary reason. Filter chips at the top narrow the list to Approve / Review / Reject. An OCR badge marks invoices extracted via LLM vision.

**Upload** — drag one or many PDFs onto the upload area, or use the top-right *"Upload invoice"* button (which opens the file picker from any page). Single uploads redirect to a **live-run view**; batches drop straight into the dashboard as each finishes.

**Live-run view** (`/runs/{id}/live`) — as the pipeline processes an invoice, a Server-Sent Events stream animates each of the seven stages (Ingest → Extract → Normalize → Retrieve PO candidates → Match line items → Reconcile → Decide) with real timing and structured metadata (matched PO, extraction method, check pass/warn/fail counts). When the pipeline finishes, a decision panel slides in with a link to the full report.

**Report view** (`/runs/{id}`) — the full audit trail: decision + one-sentence why, every business-rule check with its verdict and evidence, line-item reconciliation table, extracted fields with the exact text quotes they came from, links to the source PDF and any related prior runs (for near-duplicate cases).

**JSON API** — `GET /api/runs` lists every run; `GET /api/runs/{id}` returns a single audit record; `GET /api/status` returns live worker counts (used by the dashboard's in-flight banner).

---

## The 15 shipped fixtures

Every decision path is covered by at least one fixture. Together they produce **6 APPROVE, 7 REVIEW, 2 REJECT**.

| # | Fixture | What it demonstrates | Expected |
|---|---|---|---|
| 1 | `01-happy-1.pdf` | Clean invoice, exact PO match | APPROVE |
| 2 | `02-happy-2.pdf` | Small variance within tolerance | APPROVE |
| 3 | `03-split-3of3.pdf` | Third of three partial invoices — PO state modelling | APPROVE |
| 4 | `04-ambiguous-po.pdf` | *"PO 482"* matches 4 candidates — refusing to guess | REVIEW |
| 5 | `05-lineitem-mismatch.pdf` | Total matches PO but one line item is out-of-scope | REVIEW |
| 6 | `06-near-dup.pdf` | Same vendor + amount + date, invoice number differs by 1 char | REVIEW |
| 7 | `07-exact-dup.pdf` | Exact duplicate of a previously approved invoice | REJECT |
| 8 | `08-unknown-vendor.pdf` | Vendor not in the approved master, fuzzy score below floor | REJECT |
| 9 | `09-bec-attack.pdf` | Business Email Compromise — invoice bank account differs from vendor master | REVIEW |
| 10 | `10-minimalist.pdf` | Sparse plain-text layout (no ruled tables) — extraction robustness | APPROVE |
| 11 | `11-letter-format.pdf` | Prose / letter-style invoice — extraction robustness | APPROVE |
| 12 | `12-missing-invnum.pdf` | Invoice number field absent — required-field check | REVIEW |
| 13 | `13-currency-mismatch.pdf` | Invoice priced in USD, PO in INR — R3 currency check | REVIEW |
| 14 | `14-low-confidence.pdf` | Extraction marks `grand_total` LOW confidence — anti-hallucination guard | REVIEW |
| 15 | `15-scanned-invoice.pdf` | Rasterised paper scan (no text layer) — OCR via LLM vision | APPROVE |

Running the pipeline **twice** on the same fixtures produces 15 REJECTs on the second pass — file-level SHA256 dedup catches every re-submission before any LLM call.

---

## Business rules

Every invoice goes through ten checks. Each produces PASS / WARN / FAIL with structured evidence. The final decision is a pure function of the check results.

| ID | Check | Behavior |
|---|---|---|
| R1 | Vendor identity | Exact / alias / fuzzy match against the vendor master; below-floor fuzzy → **REJECT** |
| R2 | PO existence & match | Exact reference OPEN → PASS; ambiguous / inferred / unknown → WARN |
| R3 | Currency | Must match PO; mismatch → WARN (routes to review, never rejects) |
| R4 | Amount vs PO | Tolerance = `min(2% of PO, ₹500)`, hard limit 5%. Includes `subtotal + tax_total = grand_total` self-consistency |
| R5 | Duplicate | Exact key match to a prior APPROVED (within 90 days) → **REJECT**. Near-dup by Levenshtein-1 on invoice number → WARN |
| R6 | Line items | Deterministic exact match first, then AI shortlist matching; unmatched lines or quantity overrun → WARN |
| R7 | Required fields | Missing OR extracted with LOW confidence → WARN (never rejects — reviewer can supply) |
| R8 | Dates | `invoice_date` within `[po.valid_from − 7d, po.valid_until + 30d]`. Also flags future-dated (>30d) and ancient (>365d) |
| R9 | Tax sanity | Implied rate `tax_total / subtotal` within `[0%, 30%]` |
| R10 | Payment instructions | Bank account cross-check against vendor master — the primary defense against Business Email Compromise |

Only two check outcomes route to REJECT: exact duplicate (R5) and unknown vendor (R1). Every other issue routes to REVIEW with a specific recommended action, because most real-world "rejections" in accounts payable are actually "return to vendor," which is a human action.

All thresholds live in `data/config.json` — nothing is hard-coded in Python source.

---

## Architecture

Seven pipeline stages, run sequentially per invoice:

```
Ingest → Extract → Normalize → Retrieve → Line items → Reconcile → Decide → Explain
```

Each stage is a pure function; the run record accumulates state as we go. Every stage's status, timing, and errors are written to `runs/<run_id>.json` — that record is the audit trail. The HTML report is rendered from it (no LLM in the explanation path).

**AI is used in exactly two places:**

1. **Extraction** — reads messy vendor PDFs and returns schema-constrained JSON with per-field source quotes. Handles both text PDFs and scanned images (via LLM vision).
2. **Line-item semantic matching** — when deterministic string matching fails, the model receives a shortlist of PO `line_id`s and must return one of them or the literal `"UNMATCHED"`. It cannot invent identifiers.

Everything else is deterministic: file-level dedup, vendor lookup (fuzzy match via `rapidfuzz`), PO candidate retrieval and scoring, all ten business rules, and the final decision policy.

### Anti-hallucination guards

1. **Source-quote validation** — every extracted numeric field must reference a string that actually appears in the PDF's OCR text. Fields whose quotes don't validate get downgraded to LOW confidence, which routes through R7 to REVIEW.
2. **Shortlist-constrained line matching** — the AI can only return a `po_line_id` from the list we supply, or the literal `"UNMATCHED"`.
3. **Deterministic PO retrieval** — the AI never chooses a PO from an unrestricted candidate set. Filtering is deterministic; scoring is deterministic. Only line-item description matching (a smaller, bounded problem) uses AI.

### OCR via LLM vision

Scanned image PDFs (no text layer) are detected at ingest and handled by the same LLM provider used for text extraction — both Anthropic Claude and OpenAI GPT-4o accept image inputs natively. Each page is rasterized at 200 DPI, downscaled to 1500 px on the longest edge, JPEG-encoded, and sent as image content alongside the extraction prompt. The audit record notes `extraction_method = "vision"` and the report displays a small OCR badge in the header.

If the vision endpoint is unavailable (no API key, provider outage, or `llm.vision_enabled: false` in config), the pipeline falls back to any cached extraction and, failing that, routes to REVIEW with an explicit reason.

---

## Configuration

Every threshold, weight, and integration point lives in `data/config.json`:

| Section | Purpose |
|---|---|
| `tolerance` | Amount tolerances for R4 (`amount_pct`, `amount_abs`, `amount_hard_pct`) |
| `vendor` | R1 fuzzy match thresholds (`fuzzy_pass`, `fuzzy_warn`) |
| `po` | R2 retrieval — amount window, date buffers, scoring weights, dominance gap |
| `date_sanity` | R8 forward/backward date tolerance |
| `duplicate` | R5 dedup window (days) and Levenshtein threshold |
| `tax` | R9 implied-rate band |
| `line_items` | R6 AI shortlist match threshold |
| `llm` | Provider selection, vision toggle, per-provider model IDs, temperature, retries |
| `currency_default` | Fallback currency when the invoice doesn't specify |

### LLM provider setup

The demo runs offline against cached extractions. For live LLM calls on new invoices, set the API key for the configured provider.

**Anthropic (default):**
1. Sign up at [console.anthropic.com](https://console.anthropic.com/)
2. Add credit at the billing page
3. Create an API key at [console.anthropic.com/settings/keys](https://console.anthropic.com/settings/keys)
4. Export the key: `export ANTHROPIC_API_KEY=sk-ant-...`

**OpenAI:**
1. Sign up at [platform.openai.com](https://platform.openai.com/)
2. Add a payment method at [platform.openai.com/account/billing](https://platform.openai.com/account/billing) ($5 minimum is more than enough)
3. Create an API key at [platform.openai.com/api-keys](https://platform.openai.com/api-keys)
4. Switch the provider by editing one field in `data/config.json`:
   ```jsonc
   "llm": { "provider": "openai", ... }
   ```
5. Export the key: `export OPENAI_API_KEY=sk-...`

**Model choices (defaults):**

| Provider | Extraction | Line-item match | Vision (OCR) |
|---|---|---|---|
| Anthropic | `claude-sonnet-5` | `claude-haiku-4-5-20251001` | `claude-sonnet-5` |
| OpenAI | `gpt-4o` | `gpt-4o-mini` | `gpt-4o` |

Extraction and vision use the accuracy-first model; line-item matching uses a cheaper, faster model for its bounded classification task. All model IDs are configurable per provider under `llm.providers.<name>` in `data/config.json`.

### Graceful degradation

If the API key is missing, the provider is unreachable, or the configured provider name is unknown, the pipeline never crashes. Extraction throws `LLMUnavailable`, which is caught at the pipeline layer, and the invoice routes to REVIEW with an actionable message naming the specific environment variable to set.

### Adding a third provider

The pattern is roughly 15 lines in `src/llm.py`:

1. Write a class implementing `_raw_call` and `_raw_call_vision` returning strings
2. Register it in the `PROVIDERS` dict
3. Add a `providers.<name>` block to `data/config.json`
4. Set `llm.provider` to the new name and export the appropriate API key

Nothing else in the pipeline changes.

---

## Testing

79 tests, ~7 seconds:

```bash
python -m pytest tests/ -q
```

Split into three layers:

- **Decision policy tests** (`test_decide.py`) — synthetic check results in, decisions out. Fully deterministic. Locks down the decision layer independent of everything else.
- **Business rule tests** (`test_reconcile.py`) — synthetic invoice + PO fixtures in, per-rule PASS / WARN / FAIL out. Fully deterministic. Also covers PO retrieval scoring, provider abstraction, and prompt schema coverage.
- **Golden-run tests** (`test_golden.py`) — end-to-end pipeline against the 15 fixture PDFs. Asserts each fixture's expected decision and primary reason, and verifies PO state mutations and file-level dedup on second run.

The LLM's non-determinism is contained by shipping cached extractions with the fixtures — the decision layer is exercised end-to-end without any live model call.

---

## Data & state

| Path | Contents | Regenerated by `reset_demo.py`? |
|---|---|---|
| `data/vendors.json` | Vendor master — canonical names, aliases, tax IDs, bank accounts | No (checked-in seed) |
| `data/pos_seed.json` | Purchase-order master (frozen) | No (checked-in seed) |
| `data/pos_live.json` | Mutable PO state; decrements on APPROVE | Yes (copies from seed) |
| `data/processed_hashes.json` | SHA256 → run_id index for file-level dedup | Yes (cleared) |
| `data/prior_invoices.json` | Approved-invoice ledger for R5 duplicate detection | Yes (cleared) |
| `data/config.json` | All thresholds, weights, model IDs | No |
| `runs/<run_id>.json` | Full audit record per invoice | Yes (cleared) |
| `reports/<run_id>.html` | Rendered reviewer report | Yes (cleared) |
| `processed/` | Archived source PDFs after successful ingest | Yes (cleared, subdirs preserved) |
| `inbox/` | Drop-in directory for CLI batch mode | Not touched |
| `tests/fixtures/invoices/` | 15 fixture PDFs | Never (checked-in) |
| `tests/fixtures/extracted_cache/` | Cached LLM extractions keyed by SHA256 | Never (checked-in) |

Everything the dashboard shows lives on disk. Stopping the web server does not erase run history — it persists across restarts. To wipe all runs and start fresh, run `python reset_demo.py`.

---

## Project structure

```
invoice-processor/
├── data/                         # config, vendor master, PO master, live state
├── src/
│   ├── schemas.py                # Pydantic models (Invoice, PO, RunRecord, ...)
│   ├── config.py                 # config loader, path resolver, provider dispatch
│   ├── llm.py                    # provider adapter (Anthropic + OpenAI, text + vision)
│   ├── ingest.py                 # file validation, dedup, text extraction, run init
│   ├── extract.py                # LLM extraction (text + vision), source-quote validation
│   ├── normalize.py              # date, decimal, vendor canonicalization (deterministic)
│   ├── retrieve.py               # PO candidate retrieval + scoring (deterministic)
│   ├── lineitem_match.py         # deterministic + AI shortlist line-item matching
│   ├── reconcile.py              # R1–R10 check functions (pure)
│   ├── decide.py                 # decision policy (pure function over check results)
│   ├── explain.py                # HTML report rendering (no LLM)
│   └── pipeline.py               # end-to-end orchestrator with stage callback
├── templates/                    # Jinja2 templates for per-invoice reports and summary
├── web/
│   ├── app.py                    # FastAPI app: dashboard, upload, SSE, JSON API
│   └── templates/                # dashboard, live-run view, base layout
├── tests/
│   ├── test_decide.py            # decision-policy tests
│   ├── test_reconcile.py         # rule + retrieval + provider abstraction tests
│   ├── test_golden.py            # end-to-end fixture tests
│   ├── conftest.py               # pytest fixtures + state reset
│   └── fixtures/
│       ├── invoices/             # 15 fixture PDFs
│       ├── extracted_cache/      # cached LLM extractions (SHA256 keyed)
│       └── generate_fixtures.py  # regenerates PDFs + caches (requires API key)
├── run.py                        # CLI: batch-process a folder of PDFs
├── serve.py                      # Launch the web UI (uvicorn)
├── reset_demo.py                 # Clear runs/reports/mutable state, restore seed
└── requirements.txt
```

---

## Command reference

```bash
# Reset all runs and mutable state; restore data/pos_live.json from seed
python reset_demo.py

# Process a folder of PDFs from the command line (leaves source files in place)
python run.py tests/fixtures/invoices/ --no-move

# Process a folder in production mode (moves each PDF into processed/ after handling)
python run.py inbox/

# Launch the web UI
python serve.py                   # http://127.0.0.1:8000
python serve.py --port 8080       # custom port
python serve.py --reload          # auto-restart on code changes (development)

# Run the test suite
python -m pytest tests/ -q

# Regenerate fixture PDFs (requires an API key; new SHAs invalidate the shipped cache)
python tests/fixtures/generate_fixtures.py
```

---

## Design decisions worth calling out

Some capabilities were deliberately left out of scope. Each has a defensible reason and a clear path to production:

- **Email ingestion** — the `inbox/` folder stands in for what would be an IMAP or Microsoft Graph integration in production. Attachment extraction, sender allow-listing, and content-hash dedup are well-understood off-the-shelf components; swapping the input source doesn't require touching the pipeline.
- **Real FX conversion** — currency mismatch (R3) routes to REVIEW without doing rate lookups. Production would pull rates from a licensed feed with rate-date pinning.
- **Real tax jurisdiction engine** — R9 does a sanity band check (implied rate in `[0%, 30%]`). Production tax validation needs a jurisdiction-aware rate table with product-category logic.
- **Reviewer UI actions** — the reviewer report includes action buttons (Approve / Return to vendor / Reassign PO / Add note) that render but don't yet mutate state. The `reviewer_feedback` schema is defined; wiring is straightforward.
- **Multi-invoice per PDF** — one invoice per file is assumed. Vendor monthly bundles would need a page-classification step before extraction.
- **File watcher / daemon** — CLI and web-triggered only. Production would be event-driven (queue, cron, or file-system watch).
- **Concurrent-safe database** — JSON files are used for transparent debugging. PO state mutations use a threading lock so parallel web uploads don't lose updates, but true concurrent-safe storage (Postgres with transactions) is a v2 change.
- **Confidence-score calibration** — `HIGH` / `MEDIUM` / `LOW` are heuristic labels, not calibrated probabilities.

Each of these is a scope decision, not a gap.
