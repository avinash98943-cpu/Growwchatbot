# Architecture — Groww Mutual Fund FAQ Assistant

| | |
|---|---|
| **Companion doc** | [`PRD.md`](./PRD.md) |
| **Status** | Implemented (demo) |
| **Corpus** | 5 allow-listed Groww pages · 1 AMC · 4 schemes |
| **Stack** | Python 3.14.6 · FastAPI · ChromaDB · all-MiniLM-L6-v2 · Groq client (`qwen/qwen3.8-27b`, wired but unused in the demo) |
| **Demo mode** | Extractive (no key required); snapshot pinned at 2026-11-29 |

---

## 1. Purpose

This document describes *how* the assistant is built: the components, the data that flows between them, the contracts at each boundary, and the failure behaviour. It is deliberately organised around the four RAG stages the brief requires — **Loading → Chunking → Embedding → Retrieval** — plus generation, because each stage is a separately runnable module with its own on-disk artifact.

The governing principle is **retrieval-grounded constraint**: the model never supplies a fact the corpus does not contain, and it never supplies the citation — code attaches it from chunk metadata. Trust is structural, not prompt-dependent.

---

## 2. Architecture at a glance

```
                          ┌─────────────────────────────────────────────┐
   Browser (chat UI)      │  app/static/  index.html · styles.css · app.js│
                          │  • PII scan in-browser → mask + block        │
   ──────────────────►    └───────────────────────┬─────────────────────┘
                                                  │ POST /api/chat {message}
                                                  ▼
                          ┌─────────────────────────────────────────────┐
                          │  app/server.py  (FastAPI)                   │
                          │  • static mount  • request validation       │
                          │  • rate/size limits  • no request logging   │
                          └───────────────────────┬─────────────────────┘
                                                  ▼
   ┌──────────────────────────────────────────────────────────────────────────┐
   │  pipeline/stage5_generation.py                                           │
   │                                                                          │
   │  guardrails.detect_pii ──► block (pre-retrieval, pre-log)                │
   │  guardrails.detect_advice ──► refuse + educational link                  │
   │                     │                                                    │
   │                     ▼                                                    │
   │  stage4_retrieval.retrieve()                                             │
   │    scheme detect → query expand → Chroma filter → top-k                  │
   │    → section dedupe → fact boost → confidence gate                       │
   │                     │                                                    │
   │                     ▼                                                    │
   │  Groq call (grounded prompt)  ── or ──  extractive fallback              │
   │                     │                                                    │
   │                     ▼                                                    │
   │  post-validation: ≤3 sentences · no advice · numbers grounded           │
   │  citation bound from chunk metadata (never model output)              │
   └──────────────────────────────────────────────────────────────────────────┘
                                                  │
                                                  ▼
                                        Answer contract JSON
```

**Offline build path** (run once, or on refresh):

```
5 URLs ──► stage1_loading ──► documents.jsonl ──► stage2_chunking ──► chunks.jsonl
                                                                          │
                                                              stage3_embedding
                                                                          │
                                                                          ▼
                                                                    chroma_db/
```

---

## 3. Component inventory

| Layer | File | Responsibility | Artifact |
|---|---|---|---|
| Config | `config.py` | Single source of truth: URLs, schemes, aliases, thresholds, model ids, paths | — |
| Util | `pipeline/normalize.py` | Whitespace/unicode normalisation, sentence splitting, token estimate, slugs | — |
| Guard | `pipeline/guardrails.py` | PII regexes, advice/opinion classifier, performance-intent detector | — |
| **Stage 1** | `pipeline/stage1_loading.py` | Fetch (cache-aware), strip chrome, segment sections, extract atomic facts | `data/raw/*.html`, `data/processed/documents.jsonl` |
| **Stage 2** | `pipeline/stage2_chunking.py` | Fact-atomic chunks + prose packing, contextual prefixes, metadata | `data/processed/chunks.jsonl` |
| **Stage 3** | `pipeline/embedder.py` | all-MiniLM-L6-v2 inference (mean pool + L2), offline-first weights | — |
| **Stage 3** | `pipeline/stage3_embedding.py` | Batch encode, cosine collection, idempotent rebuild | `chroma_db/`, `index_manifest.json` |
| **Stage 4** | `pipeline/stage4_retrieval.py` | Scheme resolution, expansion, filtered search, dedupe, boost, gate | `RetrievalResult` |
| **Stage 5** | `pipeline/stage5_generation.py` | Grounded prompt, validation, citation binding, fallbacks | Answer contract JSON |
| API | `app/server.py` | `/api/chat`, `/api/health`, `/api/corpus`, static mount | — |
| UI | `app/static/*` | Chat surface, citation cards, disclaimer, trace panel | — |
| Ops | `scripts/build_index.py` | Runs stages 1→3 end to end | — |
| Ops | `scripts/eval_run.py` | Golden / refusal / PII eval matrix | console report |

Each stage is importable (`python -m pipeline.stageN_*`) and idempotent: re-running produces the same artifacts from the same snapshots.

---

## 4. Stage contracts

### 4.1 Stage 1 — Loading

**Input:** five URLs in `config.ALL_DOCS`. Nothing else is ever fetched.

| Page | URL |
|---|---|
| AMC overview | `https://groww.in/mutual-funds/amc/hdfc-mutual-funds` |
| Large Cap | `https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth` |
| Flexi Cap | `https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth` |
| ELSS | `https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth` |
| Mid Cap | `https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth` |

**Behaviour**
1. **Fetch with cache.** If `data/raw/{id}.html` exists and `--refresh` is absent, reuse the snapshot and its `manifest.json` timestamp. This makes "Last updated from sources" reproducible.
2. **Flatten.** `BeautifulSoup(lxml)`; drop `script/style/noscript/svg/button/form/iframe`; emit text only at the *top of each inline run* (prevents the label/value duplication that nested `div > span` produces).
3. **Trim.** Start at the real H1 — the occurrence of the page title followed within 12 lines by a content anchor (`AUM`, `Min. for SIP`, `Expense ratio`, `Equity`, …) — which skips the nav and the AMC's fund-house sidebar. End at the first footer marker.
4. **Segment.** Split on the page's real section headings (`Minimum investments`, `Exit Load`, `Exit load, stamp duty and tax`, `Investment Objective`, `Fund house`, …). Drop sections with no bearing on the supported facts (`Holdings`, `Return calculator`, `Compare similar funds`, `Fund management`, glossary, the 84-row AMC fund table).
5. **Extract facts.** Label→value adjacency for stat cards, plus targeted patterns for benchmark, exit load (including `Nil`), riskometer, ELSS lock-in, and the consolidated summary sentence.

**Output** — one JSON object per line:

```json
{
  "doc_id": "hdfc-elss",
  "doc_type": "scheme",
  "scheme_name": "HDFC ELSS Tax Saver Fund Direct Plan Growth",
  "category": "elss",
  "url": "https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth",
  "fetched_at": "2026-11-29",
  "sections": [{"heading": "Minimum investments", "lines": ["..."]}],
  "facts": [{"fact_type": "lock_in", "label": "Lock-in period",
             "value": "3-year lock-in", "section": "Lock-in", "source": "page"}]
}
```

**Guarantee:** `--verify` asserts every `url` ∈ the five-URL allow-list.

### 4.2 Stage 2 — Chunking

**Strategy: section-aware, fact-block-atomic, with a table-to-sentence normaliser.**

Mutual-fund facts are key–value pairs, not prose. Fixed windows shred them. So:

| Rule | Implementation |
|---|---|
| Facts are atomic | One chunk per fact, rendered into a self-contained sentence |
| Context prefix | `"{scheme} · {section} — {text}"` is what gets embedded |
| Prose packed | Greedy fill to 350 tokens, hard cap 600, 1-sentence overlap on split |
| Stat rows normalised | `Expense ratio / 0.99%` → `HDFC Large Cap Fund Direct Growth has an expense ratio of 0.99%.` |
| Hero/stat noise dropped | Scheme hero section and dated historical `Exit Load` rows are not chunked |
| Performance tagged | `is_performance=true` when a chunk carries return figures |

**Example chunks**

```
fact   HDFC ELSS Tax Saver Fund Direct Plan Growth has a 3-year lock-in.
fact   HDFC ELSS Tax Saver Fund Direct Plan Growth has no exit load
       (the scheme page lists exit load as Nil).
prose  If you redeem within one year, returns are taxed at 20%. …
```

**Output:** `chunks.jsonl` with `chunk_id` (`{scheme}::{section}::{ordinal}`), `text`, `embed_text`, and the full metadata block (§6). Typical build: **≈57 chunks, 35 of them atomic facts**, max 114 tokens.

### 4.3 Stage 3 — Embedding

**Model:** `sentence-transformers/all-MiniLM-L6-v2`, 384 dimensions, max 256 tokens.

**Why not the `sentence-transformers` package:** it imports scikit-learn → scipy, and scipy's `_lsap` native DLL is blocked by application-control policy on this machine. `pipeline/embedder.py` reproduces the model's exact output with `transformers` + `torch`: tokenise → forward → mean-pool over the attention mask → L2 normalise. Fewer dependencies, identical vectors, and the pooling step becomes visible in the demo.

**Store:** ChromaDB `PersistentClient(path="chroma_db")`, collection `hdfc_mf_faq`, space `cosine`.

**Idempotency:** the collection is dropped and recreated on every build, so counts can never drift. `--verify` asserts `collection.count() == len(chunks)`.

### 4.4 Stage 4 — Retrieval

```
question
   │
   ├─ detect_scheme()      longest alias match ("elss tax saver" beats "elss")
   ├─ detect_intent()      longest keyword match → expense_ratio | exit_load | …
   ├─ expand_query()       "fees"→"expense ratio", "penalty"→"exit load", …
   │
   ├─ where = {"scheme_id": …}   (omitted when no scheme is resolved)
   ├─ Chroma query  top_k = 8, cosine
   │
   ├─ dedupe by (scheme_id, section), keep best
   ├─ boost: +0.15 if fact_type == intent, +0.05 if section matches intent hint
   ├─ sort → top_n = 4
   │
   └─ gate: anchored question (scheme or intent recognised)
              confident if  best_raw ≥ 0.30
                         or  (fact_type == intent and best_raw ≥ 0.22)
            unanchored question
              confident only if  best_raw ≥ 0.60
```

**Why the three-part gate:** fact chunks are 10–20 tokens and score lower against long questions than prose does. A single 0.30 threshold would reject correct fact hits. The second clause only fires when the intent *and* the fact type agree — a strong precision signal. The third bar covers questions that name neither a scheme nor a fact type: with no anchor, "AUM of HDFC Mutual Fund" (0.87) and "the fund manager's education" (0.44) are both just "similar", so the unanchored case needs a higher absolute score to stay confident.

**Why the boost:** "right scheme, wrong section" is the dominant retrieval error. If the user asks for exit load and the scheme's exit-load chunk is in the candidate set, the boost makes it win.

**Why dedupe by section:** without it, four near-identical `Fund house` chunks can consume the whole context window.

### 4.5 Stage 5 — Generation

**Model:** Groq `qwen/qwen3.8-27b` (env `GROQ_MODEL`), temperature 0.1, max 220 tokens.

**Prompt policy (system prompt, non-negotiable):** answer only from context · ≤3 sentences · no advice/comparison/performance · copy figures exactly · never output a URL · reply `NOT_IN_CONTEXT` if unsupported.

**Citation is code-owned.** The model returns text only. `_pick_citation()` selects the highest-ranked chunk whose `fact_type` matches the intent (else the top chunk) and attaches its `source_url`, `source_title` and `section`. This makes "exactly one correct citation" structurally true.

**Post-validation, in order:**

| Check | Failure behaviour |
|---|---|
| `NOT_IN_CONTEXT` | Return `not_found` with the closest scheme link |
| > 3 sentences | Trim at the third sentence |
| Banned phrases (`you should`, `best fund`, `guaranteed`, …) | Fall back to extractive answer |
| Any number in the answer absent from the context | Fall back to extractive answer |
| Groq error / timeout / no API key | Extractive mode (top chunk, verbatim) |

The numeric check is the last line of defence against a hallucinated expense ratio: every digit in the answer must appear in the retrieved context.

---

## 5. Query lifecycle (timings)

| Step | Component | Typical | Notes |
|---|---|---|---|
| 1 | FastAPI validate | <1 ms | 500-char cap, non-empty |
| 2 | PII scan | <1 ms | 6 regexes, no I/O |
| 3 | Advice scan | <1 ms | 16 patterns |
| 4 | Embed query | 8–25 ms | single forward pass |
| 5 | Chroma search | 3–10 ms | 57 vectors, in-process |
| 6 | Dedupe + boost | <1 ms | pure Python |
| 7 | Groq completion | 0.6–2.5 s | network-bound |
| 8 | Validate + bind citation | <1 ms | — |
| **Total** | | **~1–3 s** | ~50 ms in extractive mode |

Cold start: model load 5–30 s (cached after first run). The API warms the embedder at startup so the first user request is not the one that pays for it.

---

## 6. Data model

### Chroma metadata (per chunk)

| Field | Type | Used for |
|---|---|---|
| `chunk_id` | str | Trace display, dedupe |
| `text` | str | Display + LLM context (no prefix) |
| `scheme_id` | str | **Pre-filter key** |
| `scheme_name`, `short_name` | str | Grounding, UI label |
| `category` | str | `large_cap \| flexi_cap \| elss \| mid_cap \| amc` |
| `section` | str | Citation label, dedupe key, boost hint |
| `chunk_type` | str | `fact \| prose` |
| `fact_type` | str | Boost match; `general` when not a fact |
| `is_performance` | bool | Reserved for down-ranking |
| `source_url` | str | **Citation** (allow-listed) |
| `source_title` | str | Citation card title |
| `fetched_at` | str | "Last updated from sources" |
| `token_count` | int | Chunk QA |
| `ordinal` | int | Ordering within section |

### Answer contract

```json
{
  "type": "answer | clarify | refuse | pii_block | not_found",
  "answer": "… ≤ 3 sentences …",
  "citation": {"title": "…", "url": "https://groww.in/…", "section": "Exit load"},
  "last_updated": "2026-11-29",
  "refusal_reason": null,
  "mode": "llm | extractive | curated | guardrail",
  "trace": {"query": "…", "scheme": "hdfc-elss", "intent": "exit_load",
            "best_score": 0.62, "retrieved": [{"chunk_id": "…", "score": 0.62}]}
}
```

`trace` powers the UI's "How this answer was found" panel — it is the demo's proof that retrieval happened.

---

## 7. Guardrails — defence in depth

| Layer | Where | Catches | On trigger |
|---|---|---|---|
| L0 PII (browser) | `app.js`, before `fetch` | PAN, Aadhaar, OTP, email, phone, account/folio | Value masked on screen, request never sent |
| L1 PII (server) | before retrieval | same patterns, for non-browser callers | Fixed message, value never echoed or logged |
| L2 Advice | before retrieval | should I / is it good / best fund / recommend / my portfolio / for me | Fixed refusal + general educational link |
| L3 Performance | before retrieval | returns, CAGR, "how much would I have made" | Redirect to scheme page, no figures ranked |
| L4 Retrieval gate | retrieval | unsupported questions | `not_found` + closest link |
| L5 Prompt | generation | out-of-context answering | `NOT_IN_CONTEXT` |
| L6 Output scan | post-generation | advice verbs, banned claims, model-generated links | Fall back to extractive |
| L7 Numeric grounding | post-generation | invented figures | Fall back to extractive |
| L8 UI | client | — | Persistent "Facts-only. No investment advice." |

L1–L3 short-circuit before embedding, so sensitive text is never vectorised or persisted. The server logs no request bodies.

---

## 8. Degradation matrix

| Condition | Behaviour | User sees |
|---|---|---|
| No `GROQ_API_KEY` | Extractive mode | Correct fact + citation, small "extractive" badge |
| Groq 401 / 429 / timeout | Extractive fallback | Answer, `mode: extractive` |
| Model slug rejected | Extractive fallback + stderr warning | Answer, not a 500 |
| Chroma collection missing | HTTP 503 | "Run the index build" hint |
| Embedding model unavailable | Startup error | Explicit, not a silent empty index |
| Page markup changed | `--verify` shows missing facts | Build-time signal, not bad answers |
| Low-confidence query | `not_found` | Honest gap + closest page link |

The demo never hard-fails for want of a key, and never silently answers without a citation.

---

## 9. Runtime topology

```
┌──────────────────────── single process ────────────────────────┐
│  uvicorn app.server:app                                         │
│    ├── FastAPI routes                                           │
│    ├── static/  (chat UI)                                       │
│    ├── embedder  (torch, CPU, ~90 MB model, warmed at startup)   │
│    └── Chroma PersistentClient  (embedded, no server)           │
└─────────────────────────────────────────────────────────────────┘
              │                                   │
              ▼                                   ▼
        chroma_db/ (sqlite + hnsw)        api.groq.com (HTTPS)
```

No external vector service, no database server, no auth — deliberate for a demo. Everything runs on one machine with `uvicorn app.server:app`.

---

## 10. Key design decisions

| # | Decision | Rationale | Cost |
|---|---|---|---|
| D1 | Fact-atomic chunks | Key–value facts cannot survive fixed windows | More chunks, less prose context |
| D2 | Context prefix before embedding | Fixes "right fact, wrong scheme" | Slightly longer embeddings |
| D3 | Citation from metadata, not the model | Makes R7/R8 structurally true | Cannot cite a page the retriever missed |
| D4 | Three-part confidence gate | Short fact chunks score lower than prose; unanchored questions need a stricter bar | Three thresholds to tune |
| D5 | transformers instead of sentence-transformers | Avoids blocked scipy DLL | ~40 lines of pooling code |
| D6 | Extractive fallback | Demo survives a missing key | Answers are terser offline |
| D7 | Numeric grounding check | Stops invented expense ratios | May reject valid paraphrase |
| D8 | Locked 5-URL corpus | Compliance + reproducibility | Cannot answer statement-download steps |
| D9 | Explicit stage modules | The brief's core requirement; debuggable | More files, more commands |
| D10 | PII blocked in the browser first | The identifier never reaches the server or logs | Two copies of the regexes (client + server) |

---

## 11. Observability & evaluation

- `python -m pipeline.stage1_loading --verify` — documents, sections, facts, allow-list assertion.
- `python -m pipeline.stage2_chunking --stats` — counts by scheme/type, token histogram, sample facts.
- `python -m pipeline.stage3_embedding --verify` — vector count vs chunk count.
- `python -m pipeline.stage4_retrieval --query "…"` — ranked chunks with scores (tuning surface).
- `python -m pipeline.stage5_generation --query "…"` — full answer contract JSON.
- `scripts/eval_run.py` — golden (7), refusal (5), PII (4) sets from the PRD; prints pass/fail per case.
- `GET /api/health` — mode, model id, chunk count, build timestamp.
- `GET /api/corpus` — the five documents with fetch dates.

---

## 12. Extension points

| Need | Change |
|---|---|
| Add schemes | Append to `config.SCHEMES`, rebuild index (no code change) |
| Add an AMC | Generalise `AMC_DOC` into a list; `amc` metadata already exists |
| Real statement guidance | Add one Groww help-centre URL to the allow-list and rebuild |
| Streaming answers | Stream Groq tokens; keep citation binding server-side |
| Hybrid search | Add BM25 over `text` and fuse with cosine (RRF) |
| Scheduled refresh | Cron `stage1 --refresh && stage2 && stage3` |
| Auth / rate limiting | Add middleware at `app/server.py` |

---

## 13. Known constraints

1. **Statement download is a corpus gap.** None of the five pages document the steps. The assistant says so explicitly and cites the page that lists CAMS as registrar — it does not invent a procedure.
2. **ELSS exit load** is `Nil` on the page, surfaced as "no exit load" with the page's wording in parentheses.
3. **AUM in the page's "About" paragraph is wrong** (it repeats the AMC's total). Only the structured `Fund size (AUM)` stat card is used, so the bad figure never enters the index.
4. **Snapshot drift.** Facts are as of `fetched_at`; every citation shows that date.
5. **Single-process, no auth.** Appropriate for a demo, not for production traffic.
6. **Live Groq path untested.** The client, prompt and slug are wired, but the demo runs
   extractively so the answers are reproducible offline. Enabling a key is a deliberate
   substitution that must be re-evaluated.
