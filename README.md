# Groww · Mutual Fund Facts

A facts-only FAQ assistant for **HDFC Mutual Fund** schemes, grounded in five official
`groww.in` pages. Every answer is at most three sentences, carries exactly one source
link and a source date, and never gives investment advice.

Built as a working prototype with each RAG stage as its own runnable module:
**Loading → Chunking → Embedding → Retrieval → Generation**.

![Corpus](https://img.shields.io/badge/corpus-5%20official%20pages-00d09c) ![Model](https://img.shields.io/badge/embeddings-all--MiniLM--L6--v2-00d09c) ![Vector%20store](https://img.shields.io/badge/vector%20store-ChromaDB-00d09c)

---

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

# Build the index (fetches the 5 pages, chunks, embeds)
python scripts\build_index.py

# Run the app
uvicorn app.server:app --port 8000
```

Open <http://127.0.0.1:8000>.

**No Groq key?** The app still works. It runs in *extractive mode* — it returns the
retrieved fact verbatim with its citation. Add a key to switch to LLM answers:

```powershell
copy .env.example .env
# then set GROQ_API_KEY=... in .env
```

> **Model note.** The brief specifies `qwen/qwen3.8-27b` on Groq. The client is wired,
> but the **demo deliberately runs without a key**, so every answer on screen comes from
> the extractive path and is reproducible offline. The live LLM path was **not exercised**
> for this build; if you enable it, confirm the slug in the
> [Groq console](https://console.groq.com/keys) and set `GROQ_MODEL` in `.env` if it differs.

---

## What it answers

| Fact | Example question |
|---|---|
| Expense ratio | "Expense ratio of HDFC Flexi Cap?" |
| Exit load | "Exit load on HDFC Large Cap Fund?" |
| Minimum SIP / lump sum | "Minimum SIP for HDFC Mid Cap Fund?" |
| ELSS lock-in | "ELSS lock-in period?" |
| Riskometer | "What is the riskometer of HDFC ELSS?" |
| Benchmark | "Benchmark of HDFC Flexi Cap?" |
| Statements | "How do I download a capital gains statement?" |

## What it refuses

- **Advice / opinion** — "Should I buy HDFC Mid Cap?", "Which fund is best for me?",
  "Is ELSS safer than an FD?" → polite facts-only refusal plus a general educational link.
- **Performance** — "What returns did it give?" → no figures computed or compared; points
  to the official scheme page.
- **PII** — PAN, Aadhaar, OTP, email, phone, account/folio numbers are detected **in the
  browser**, masked on screen, and never sent to the server.

---

## The five stages

Each stage is a module with its own artifact and its own CLI.

```powershell
# 1 · LOADING — fetch the 5 pages, clean, section, extract atomic facts
python -m pipeline.stage1_loading --verify
# 2 · CHUNKING — section-aware, fact-atomic, context-prefixed
python -m pipeline.stage2_chunking --stats
# 3 · EMBEDDING — all-MiniLM-L6-v2 (384-d) into ChromaDB
python -m pipeline.stage3_embedding --verify
# 4 · RETRIEVAL — scheme filter, expansion, dedupe, boost, gate
python -m pipeline.stage4_retrieval --query "exit load for HDFC ELSS"
# 5 · GENERATION — grounded answer + citation
python -m pipeline.stage5_generation --query "expense ratio of HDFC Flexi Cap"
```

| Stage | Artifact | What you can inspect |
|---|---|---|
| Loading | `data/raw/*.html`, `data/processed/documents.jsonl` | sections and extracted facts per page |
| Chunking | `data/processed/chunks.jsonl` | every chunk with its metadata and token count |
| Embedding | `chroma_db/`, `index_manifest.json` | vector count, dimension, build time |
| Retrieval | (in memory) | ranked chunks with cosine scores |
| Generation | (in memory) | full answer-contract JSON incl. `trace` |

---

## How it works

```
5 groww.in pages
   │  Loading: fetch → strip chrome → section → extract facts
   ▼
documents.jsonl (5 docs, ~36 atomic facts)
   │  Chunking: 1 chunk per fact + packed prose, prefixed with scheme · section
   ▼
chunks.jsonl (~57 chunks)
   │  Embedding: all-MiniLM-L6-v2, 384-d, cosine
   ▼
chroma_db/
   │  Retrieval: scheme alias → intent → filter → top-8 → dedupe → boost → gate
   ▼
top-4 chunks
   │  Generation: grounded prompt → ≤3 sentences → numeric check → citation
   ▼
answer + one source link + "Last updated from sources: YYYY-MM-DD"
```

Design details worth knowing:

- **Facts are atomic.** `Expense ratio: 0.99%` is one chunk and can never be split, so
  retrieval returns a complete answer rather than half a table.
- **Every chunk is prefixed** with `"<scheme> · <section> — "` before embedding. This is
  what stops "exit load" from returning the wrong scheme.
- **The citation is attached by code**, from the chunk's metadata — the model never emits
  a URL, so a citation can't be hallucinated.
- **Numbers are checked against the context.** If the model produces a figure that isn't
  in the retrieved chunks, the answer falls back to the verbatim chunk.
- **Confidence is a three-part gate.** A question that names a scheme or a fact type is
  confident at cosine ≥ **0.30**, or ≥ **0.22** when the retrieved chunk's fact type matches
  the detected intent; a question with neither anchor must clear **0.60**. Below the gate
  the answer is `not_found` with the closest page link, never a guess.

---

## Project layout

```
config.py                     corpus, schemes, thresholds, model ids
pipeline/
  normalize.py                text + sentence utilities
  guardrails.py               PII and advice classifiers
  stage1_loading.py           Loading
  stage2_chunking.py          Chunking
  embedder.py                 all-MiniLM-L6-v2 inference
  stage3_embedding.py         Embedding → ChromaDB
  stage4_retrieval.py         Retrieval
  stage5_generation.py        Generation + validation
app/
  server.py                   FastAPI: /api/chat, /api/health, /api/corpus, /api/stages
  static/                     chat UI
scripts/
  build_index.py              stages 1→3 in one command
  eval_run.py                 acceptance matrix (18 cases)
  verify_phase0.py            Phase 0 foundation gate (13 checks)
  verify_phase1.py            Phase 1 loading gate (11 checks)
  verify_phase2.py            Phase 2 chunking gate (11 checks)
  verify_phase3.py            Phase 3 embedding gate (9 checks)
  verify_phase4.py            Phase 4 retrieval gate (12 checks)
  verify_phase5.py            Phase 5 generation gate (15 checks, no API key needed)
  verify_phase6.py            Phase 6 API/UI gate (11 checks, uses the Node DOM harness)
  ui_harness.js               Runs app.js headlessly for the Phase 6 gate
  verify_phase7.py            Phase 7 hardening gate (9 checks, includes two rebuilds)
  verify_phase8.py            Phase 8 demo-readiness gate (rehearsal + doc agreement)
data/                         snapshots + processed JSONL
chroma_db/                    persistent vector store
environment.lock.txt          exact Python + pip versions for the demo machine
PRD.md · architecture.md      product + engineering docs
```

The Phase 6 gate needs **Node.js on PATH**; it runs the real `app.js` against a stubbed
`fetch`, so it needs neither a browser nor a running server.

---

## Evaluation

```powershell
python scripts\eval_run.py
```

18 checks: 7 golden facts (correct value **and** correct scheme citation), 5 advice
refusals, 4 PII blocks, 2 shape checks. Current status: **18/18**.

---

## Corpus and constraints

The corpus is locked to exactly these five pages. Nothing else is fetched, and internal
links are never crawled.

| Page | URL |
|---|---|
| AMC overview | `groww.in/mutual-funds/amc/hdfc-mutual-funds` |
| Large Cap | `groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth` |
| Flexi Cap | `groww.in/mutual-funds/hdfc-equity-fund-direct-growth` |
| ELSS | `groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth` |
| Mid Cap | `groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth` |

- **Public sources only.** No third-party blogs, no app back-end.
- **No PII.** Detected in the browser, masked, never transmitted.
- **No performance claims.** No returns computed, quoted or compared.
- **Transparency.** ≤3 sentences, one citation, source date on every answer.

---

## Known gaps (deliberate)

1. **Statement download has no procedure in the corpus.** None of the five pages explain
   the steps. The assistant says so and cites the page that lists CAMS as registrar —
   it does not invent a procedure. This is **deliberately left as a gap for the demo** to
   keep the corpus locked to exactly five pages; adding one Groww help-centre URL would
   close it, but would require rebuilding and re-verifying every gate.
2. **ELSS exit load is `Nil`** on the page, surfaced as "no exit load" with the page's
   wording.
3. **The page's "About" paragraph reports the AMC's total AUM as the scheme's.** Only the
   structured `Fund size (AUM)` stat is indexed, so the bad figure never enters the vector
   store.
4. **Facts are as of the snapshot date** shown in each citation. Rebuild with
   `python scripts\build_index.py --refresh` to re-fetch.

---

## Demo rehearsal

The five-minute path is: **3 chips → 1 advice refusal → 1 PII block → "How it works"**.
Rehearse it without a browser:

```powershell
python scripts\verify_phase8.py
# expect: demo gate passed, exit code 0
```

The corpus snapshot is pinned at **2026-11-29**, which is the date every golden answer is
verified against. `python scripts\build_index.py --refresh` re-fetches the live pages, but
should be followed by a full gate run (`verify_phase0` … `verify_phase8`) because Groww may
have changed a fact in the meantime.

No Groq key is needed for the rehearsal — the gate asserts `mode: extractive` and that a
PAN triggers zero chat requests.

---

## Technical notes

- **Embeddings use `transformers` + `torch` directly**, not the `sentence-transformers`
  wrapper: that wrapper imports scikit-learn → scipy, whose native DLL is blocked by
  application-control policy on some managed Windows machines. `pipeline/embedder.py`
  reproduces the model exactly (mean pooling + L2 normalisation).
- **Model loading is offline-first** (`local_files_only=True` when weights are cached), so
  a corporate proxy can't stall startup.
- **HTML parsing falls back to the stdlib** when lxml's native DLL is blocked by
  application-control policy. The fallback produces byte-identical documents, so the
  index does not drift.
- **The API warms the embedder in a background thread**, so the server accepts traffic
  immediately.
- **Environment is frozen** in `environment.lock.txt`: Python **3.14.6** plus the exact
  `pip freeze` from the demo machine. `requirements.txt` is the minimum install set.
