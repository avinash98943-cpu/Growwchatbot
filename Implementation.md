# Implementation Plan — Groww Mutual Fund FAQ Assistant

| | |
|---|---|
| **Companion docs** | [`PRD.md`](./PRD.md) · [`architecture.md`](./architecture.md) |
| **Purpose** | Ordered, gate-checked build plan — one phase per RAG stage |
| **Total effort** | ≈ 4.5 person-days |
| **Current state** | All eight phases implemented and verified (18/18 acceptance checks) |

---

## 1. How to use this document

Each phase is a **self-contained unit of work** with four parts:

1. **Deliverables** — the files it creates and the artifact it leaves on disk.
2. **Tasks** — ordered, specific, no ambiguity about *what* to write.
3. **Gate** — the checks that must pass before the next phase starts. If a gate fails, stop; do not build on a broken stage.
4. **Failure modes** — the specific things that go wrong in this stage and how to recognise them.

Phases are **replayable**: you can delete the phase's artifact and rebuild it without touching later phases, because every stage reads a file, not another stage's memory.

The **Status** column is the current build state, not the plan. A fresh implementation follows the same order.

### Phase map

| Phase | Name | Depends on | Effort | Status |
|---|---|---|---|---|
| **0** | Foundation — config, env, contracts | — | 0.5 d | ✅ Verified |
| **1** | Loading | 0 | 0.5 d | ✅ Verified |
| **2** | Chunking | 1 | 0.5 d | ✅ Verified |
| **3** | Embedding | 2 | 0.25 d | ✅ Verified |
| **4** | Retrieval | 3 | 0.5 d | ✅ Verified |
| **5** | Guardrails & Generation | 4 | 0.5 d | ✅ Verified |
| **6** | API & UI | 0 (contract), 5 | 1.0 d | ✅ Verified |
| **7** | Evaluation & Hardening | 5, 6 | 0.5 d | ✅ Verified |
| **8** | Demo Readiness | 7 | 0.25 d | ✅ Verified |

```
P0 ──► P1 ──► P2 ──► P3 ──► P4 ──► P5 ──► P6 ──► P7 ──► P8
 │                                      ▲
 └────────── answer contract ───────────┘
        (P6 UI can start here, in parallel with P1–P5)
```

**Parallelisation:** Phase 6's UI shell only needs the frozen answer contract from Phase 0. A second person can build the chat surface while the pipeline is being assembled, then wire the real endpoint at the end of Phase 5.

---

## 2. Phase 0 — Foundation

**Goal:** one place that defines the corpus, thresholds, model ids and paths, plus a frozen response contract so UI and pipeline can be built independently.

**Effort:** 0.5 day · **Depends on:** nothing

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase0.py` → **13/13**.

### Deliverables

| File | Purpose |
|---|---|
| `requirements.txt` | Pinned dependency set |
| `.env.example` | `GROQ_API_KEY`, `GROQ_MODEL`, optional overrides |
| `.gitignore` | Keeps `.env`, `.venv`, `chroma_db/` out of version control |
| `config.py` | Corpus URLs, scheme aliases, thresholds, model ids, paths |
| `data/`, `chroma_db/` | Directory skeleton (each keeps a `.gitkeep`) |
| `pipeline/__init__.py`, `app/__init__.py` | Package markers so stages import as modules |
| `scripts/verify_phase0.py` | Executable gate check for every item below |

### Tasks

1. **Pin the corpus.** Define `AMC_DOC` and four `SCHEMES` entries with `id`, `name`, `short`, `category`, `url`, `aliases`. Derive `ALLOWED_URLS` from them — the allow-list must be generated, never hand-maintained.
2. **Define aliases per scheme**, longest-match wins: `elss`, `tax saver`, `flexi`, `flexi cap`, `large cap`, `mid cap`. Include the legacy name `hdfc equity fund` for Flexi Cap (its URL slug is `hdfc-equity-fund-direct-growth`).
3. **Set retrieval constants:** `TOP_K=8`, `TOP_N=4`, `MIN_SIMILARITY=0.30`, `MIN_SIMILARITY_FACT=0.22`, `MAX_ANSWER_SENTENCES=3`, `MAX_MESSAGE_CHARS=500`.
4. **Set model ids:** `EMBEDDING_MODEL_ID="sentence-transformers/all-MiniLM-L6-v2"` (repo id, not display name — this is a common first-run failure), `EMBED_DIM=384`, `GROQ_MODEL="qwen/qwen3.8-27b"` from env.
5. **Freeze the answer contract** in the docs: `type`, `answer`, `citation{title,url,section}`, `last_updated`, `refusal_reason`, `mode`, `trace`.
6. **Write the install/run commands** into the README before writing code.

### Verification

```powershell
python scripts\verify_phase0.py
# expect: 13/13 gate checks passed, exit code 0

python -c "import config; print(len(config.ALL_DOCS), len(config.ALLOWED_URLS))"
# expect: 5 5
```

### Gate

- [x] `ALL_DOCS` has exactly 5 entries; `ALLOWED_URLS` has 5 unique URLs.
- [x] Every scheme has at least 3 aliases, including one that matches the page title.
- [x] `python -c "import config"` succeeds with no side effects (no network, no file writes).
- [x] Answer contract is written down before any endpoint exists.
- [x] `data/raw`, `data/processed` and `chroma_db` exist with skeleton markers.
- [x] `.env.example`, `.gitignore`, `requirements.txt` and README commands are in place.

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| Model downloads to a 404 | Used `all-MiniLM-L6-v2` as the HF id | Use `sentence-transformers/all-MiniLM-L6-v2` |
| Ambiguous scheme matches | Alias list has generic words like `fund` | Keep aliases category-specific; longest match wins |
| Allow-list drifts | URLs duplicated in code | Always derive from `ALL_DOCS` |

---

## 3. Phase 1 — Loading

**Goal:** turn five HTML pages into five clean, sectioned documents plus atomic facts. No chunking, no embeddings.

**Effort:** 0.5 day · **Depends on:** P0

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase1.py` → **11/11**.

### Deliverables

| File | Purpose |
|---|---|
| `pipeline/normalize.py` | Whitespace/unicode cleanup, sentence split, token estimate, slug |
| `pipeline/stage1_loading.py` | Fetch + cache + extract + segment + fact extraction |
| `data/raw/{id}.html` | Five snapshots (the corpus of record) |
| `data/raw/manifest.json` | Per-URL fetch date — powers "Last updated from sources" |
| `data/processed/documents.jsonl` | 5 documents with `sections` and `facts` |
| `scripts/verify_phase1.py` | Executable gate check, including a stale-artifact test |

### Tasks

1. **Fetch with cache.** Download only if the snapshot is missing or `--refresh` is passed. Write `fetched_at` into the manifest on success. Never re-fetch on every run — the demo must be reproducible.
2. **Flatten the DOM.** Parse with `lxml`; drop `script/style/noscript/svg/button/form/iframe`. Emit text at the **top of each inline run only** (a `div` whose children are only inline tags). Emitting at every level duplicates every label/value pair.
3. **Trim to content.** Start at the real H1 — the occurrence of the page title followed within 12 lines by a content anchor (`AUM`, `Min. for SIP`, `Expense ratio`, `Equity`). This is what skips the nav *and* the AMC page's fund-house sidebar, where the AMC name also appears.
4. **Cut the footer** at the first footer marker (`Download the App`, `Contact Us`, `NSE BSE MCX`, `©`, …).
5. **Segment into sections** on the page's real headings. Drop sections with no bearing on the supported facts: `Holdings`, `Return calculator`, `Compare similar funds`, `Fund management`, glossary, and the AMC's 84-row fund table.
6. **Extract atomic facts:**
   - label → next-line value for `Expense ratio`, `Min. for SIP`, `Min. for 1st/2nd investment`, `Fund size (AUM)`
   - `Fund benchmark <index>` on one line
   - `Exit load of|for …`, plus the ELSS page's `Exit load / Nil`
   - riskometer from the standalone `Very High Risk` pill or `is rated … risk`
   - ELSS lock-in from `3Y Lock-in`
   - consolidated summary sentence as a fallback source
7. **Special-case the AMC page:** only `AUM`, `No of Schemes`, `AMC Age`; never parse the fund table (its `Expense ratio` column header and per-row exit-load text produce false facts).
8. **Write `documents.jsonl`** and add a `--verify` mode that prints sections + facts and asserts the allow-list.

### Verification

```powershell
python -m pipeline.stage1_loading --verify
# prints 5 documents, their sections and facts, then asserts the allow-list

python scripts\verify_phase1.py
# expect: 11/11 gate checks passed, exit code 0
```

Expected, per scheme: `Expense ratio`, `Minimum SIP`, `Minimum first investment`, `Minimum additional investment`, `Riskometer`, `Exit load`, `Benchmark`; ELSS additionally `Lock-in period`. AMC: 3 facts.

### Gate

- [x] 5/5 documents parsed, every `url` ∈ `ALLOWED_URLS` (asserted, not eyeballed).
- [x] Each scheme has ≥ 8 facts; ELSS has 9.
- [x] No fact value contains a sentence fragment (`1Y Returns`, `A fee payable…`).
- [x] AMC document has exactly 3 facts and stops before the fund table.
- [x] `fetched_at` is an ISO date and matches `manifest.json`.
- [x] `documents.jsonl` is reproducible from the snapshots (no stale artifact).

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| Facts duplicated (`Rank (total assets) #2 in India; Rank (total assets); #2 in India`) | Emitting text at nested levels | Emit only at the top of an inline run |
| AMC doc starts mid-sidebar | Page title matched in the fund-house list | Anchor-aware H1 selection |
| `Expense ratio = 1Y Returns` | AMC table header parsed as a stat card | Skip label/value extraction on the AMC doc |
| ELSS exit load missing | Page says `Nil`, not `Exit load of …` | Explicit `Nil` branch |
| Glossary text merged into a real section | `Understand terms` removed as junk *before* segmentation | Treat it as a heading, then drop the section |
| `FeatureNotFound: lxml` / DLL load blocked | lxml's native DLL blocked by application-control policy | `_make_soup` falls back to the stdlib `html.parser` |

### Rollback

Delete `data/processed/documents.jsonl` and re-run. Snapshots in `data/raw/` are the source of truth; no other phase is affected.

---

## 4. Phase 2 — Chunking

**Goal:** convert documents into retrievable units where a fact is never split and every chunk knows which scheme and section it came from.

**Effort:** 0.5 day · **Depends on:** P1

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase2.py` → **11/11**.

### Deliverables

| File | Purpose |
|---|---|
| `pipeline/stage2_chunking.py` | Fact-atomic chunker + prose packer |
| `data/processed/chunks.jsonl` | `chunk_id`, `text`, `embed_text`, full metadata |
| `scripts/verify_phase2.py` | Executable gate check, including a stale-artifact test |

### Tasks

1. **Emit one chunk per fact**, rendered as a self-contained sentence via templates:
   - `{scheme} has an expense ratio of {value}.`
   - `The minimum SIP amount for {scheme} is {value}.`
   - `{scheme} has an exit load {value}.` — with a `Nil` branch: `… has no exit load (the scheme page lists exit load as Nil).`
   - `{scheme} is benchmarked against the {value}.`
   - `{scheme} is rated {value}.`
   - `{scheme} has a {value}.` (lock-in)
2. **Pack prose** per section: group short label/value lines with `; `, keep paragraphs whole, greedy-fill to **350 tokens**, hard cap **600**, one sentence of overlap when a paragraph must split.
3. **Prefix every chunk before embedding:** `"{scheme} · {section} — {text}"`. Store as `embed_text`; keep the clean `text` in metadata for display.
4. **Drop noise sections** that duplicate facts or carry performance tables: scheme hero section, dated historical `Exit Load` rows.
5. **Tag performance:** `is_performance=true` when a chunk carries return figures, except fee/tax chunks (`expense ratio`, `exit load`, `stamp duty`).
6. **Build stable IDs:** `{scheme_id}::{section_slug}::{ordinal:03d}`.
7. **Copy `text` into metadata** — Chroma metadata is the only thing retrieval can read back without a second lookup.
8. **Add `--stats`**: counts by scheme and type, token histogram, sample facts, count over cap.

### Verification

```powershell
python -m pipeline.stage2_chunking --stats
# 57 chunks · 36 facts · tokens min=6 mean=23 max=114 · 0 over cap

python scripts\verify_phase2.py
# expect: 11/11 gate checks passed, exit code 0
```

Expected: **≈57 chunks**, ~36 of type `fact`, tokens `min≈6 / mean≈24 / max≈114`, zero chunks over 600.

### Gate

- [x] Every fact type present for every scheme that has it (ELSS has no exit-load fact, it has `Nil`).
- [x] `chunk_id` unique across the corpus.
- [x] No chunk over `CHUNK_MAX_TOKENS`.
- [x] Every `embed_text` starts with the scheme name.
- [x] Every `metadata.source_url` ∈ `ALLOWED_URLS`.
- [x] Reading any single fact chunk answers its question without neighbouring context.
- [x] `chunks.jsonl` is reproducible from `documents.jsonl` (no stale artifact).

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| Retrieval returns the right fact for the wrong scheme | No context prefix | Prefix `embed_text` with scheme + section |
| A chunk reads `… has an exit load of of 1%` | Template adds `of`, value already starts with `of` | Normalise before formatting |
| Prose chunk is 1,200 tokens | Long paragraph not split | Sentence-level split with overlap |
| Facts missing from the index | `text` not copied into metadata | Duplicate `text` into metadata |

### Rollback

Delete `chunks.jsonl`; Phase 3 rebuilds from it. Loading artifacts untouched.

---

## 5. Phase 3 — Embedding

**Goal:** one vector per chunk in a persistent, cosine-indexed collection.

**Effort:** 0.25 day · **Depends on:** P2

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase3.py` → **9/9**.

### Deliverables

| File | Purpose |
|---|---|
| `pipeline/embedder.py` | all-MiniLM-L6-v2 inference (mean pool + L2) |
| `pipeline/stage3_embedding.py` | Batch encode, collection rebuild, `--verify` |
| `chroma_db/` | Persistent store |
| `data/processed/index_manifest.json` | Count, dimension, model, build time |
| `scripts/verify_phase3.py` | Executable gate check, including an offline warm-start test |

### Tasks

1. **Load the model offline-first:** try `local_files_only=True`, fall back to network. A corporate proxy can stall the hub update check for minutes and block app startup.
2. **Implement mean pooling** over the attention mask, then L2-normalise. This is exactly what the sentence-transformers wrapper does; it just avoids the scikit-learn → scipy dependency chain.
3. **Cap at 256 tokens** (the model's max sequence length).
4. **Batch encode** at 32 with a progress line.
5. **Rebuild idempotently:** delete the collection, recreate with `space=cosine`, insert in batches of 128.
6. **Write `index_manifest.json`** — count, dimension, model, timestamp, seconds.
7. **Add `--verify`** asserting `collection.count() == len(chunks)`.

### Verification

```powershell
python -m pipeline.stage3_embedding
python -m pipeline.stage3_embedding --verify
# vectors 57 · chunks 57 · dimension 384 · norm 1.000000 · metadata in sync

python scripts\verify_phase3.py
# expect: 9/9 gate checks passed, exit code 0
```

Expected: `wrote 57 vectors … in ~18s`, then `vectors 57 / chunks 57`.

### Gate

- [x] Vector count equals chunk count exactly.
- [x] Dimension is 384 and every vector has unit norm.
- [x] Re-running produces the same count (idempotent).
- [x] Cold build ≤ 3 minutes on a laptop CPU.
- [x] No model download attempt on a warm start.
- [x] Stored documents and metadata match `chunks.jsonl` (no stale index).

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| `OSError: all-MiniLM-L6-v2 is not a local folder` | Repo id missing org prefix | Use `sentence-transformers/all-MiniLM-L6-v2` |
| `DLL load failed … Application Control policy` | `sentence-transformers` → sklearn → scipy | Use the transformers + torch path |
| Startup hangs for minutes | Hub update check behind a proxy | `local_files_only=True` first |
| Count drifts after re-runs | `add()` without recreating | Delete + recreate the collection each build |

### Rollback

`chroma_db/` is disposable — delete and rebuild. Never hand-edit it.

---

## 6. Phase 4 — Retrieval

**Goal:** turn a question into ≤4 ranked chunks, with an explicit refusal when the corpus does not support an answer.

**Effort:** 0.5 day · **Depends on:** P3

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase4.py` → **12/12**.

### Deliverables

| File | Purpose |
|---|---|
| `pipeline/stage4_retrieval.py` | Scheme detection, expansion, search, dedupe, boost, gate |
| CLI | `--query "…"` prints ranked chunks with scores |
| `scripts/verify_phase4.py` | Executable gate check over golden, negative and AMC cases |

### Tasks

1. **Detect the scheme** by longest alias match, so `elss tax saver` beats `elss`.
2. **Detect intent** by longest keyword match against the fact vocabulary (`expense_ratio`, `exit_load`, `min_sip`, `lock_in`, `riskometer`, `benchmark`, `statement`).
3. **Expand colloquialisms:** `fees → expense ratio`, `penalty → exit load`, `monthly → minimum sip`, `how risky → riskometer`, `index → benchmark`, `statement → capital gains statement`.
4. **Pre-filter** with `where={"scheme_id": …}` when a scheme is resolved; omit the filter for AMC-level questions.
5. **Search** top-8 cosine.
6. **De-duplicate by `(scheme_id, section)`**, keeping the best-scoring chunk — otherwise four near-identical `Fund house` chunks fill the context.
7. **Boost:** `+0.15` when `fact_type == intent`, `+0.05` when the section matches an intent hint. Sort, keep top-4.
8. **Gate:** confident if `best_raw ≥ 0.30` **or** (`fact_type == intent` and `best_raw ≥ 0.22`). The second clause exists because short fact chunks score lower than prose. A question that names neither a scheme nor a fact type has no anchor, so it must clear `MIN_SIMILARITY_UNANCHORED = 0.60` instead — otherwise "the fund manager's education" (0.44) passes the 0.30 bar.
9. **Flag `needs_scheme`** when a scheme-specific question names no scheme.
10. **Expose a debug CLI** with per-chunk scores — this is the main tuning surface.

### Verification

```powershell
python -m pipeline.stage4_retrieval --query "exit load for HDFC ELSS"
# scheme hdfc-elss · intent exit_load · confident True (best≈0.67) · rank 1 ≈0.87

python scripts\verify_phase4.py
# expect: 12/12 gate checks passed, exit code 0
```

Expected: `scheme hdfc-elss`, `intent exit_load`, `confident True (best≈0.67)`, and the `Exit load` fact at rank 1 with score ≈0.87.

### Gate

- [x] All 7 golden questions retrieve the correct section within top-4.
- [x] `"exit load for HDFC ELSS"` returns the `Nil` chunk, not a tax chunk.
- [x] `"expense ratio"` with no scheme sets `needs_scheme=True`.
- [x] An off-corpus question (`"what is the fund manager's education?"`) scores below the gate.
- [x] No filter, no crash, when a scheme is not detected.
- [x] De-duplication, top-N cap, boost and alias priority verified.

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| Right scheme, wrong section | No fact boost | Boost `fact_type == intent` |
| Wrong scheme | Prefix missing / alias too generic | Fix chunk prefix; tighten aliases |
| Correct chunk buried below prose | Single 0.30 gate | Two-part gate with fact threshold |
| Off-corpus question answered | Gate never fires | Verify `best_raw` on negative cases |

### Rollback

Retrieval is stateless. Change constants in `config.py` and re-run the CLI; no rebuild needed.

---

## 7. Phase 5 — Guardrails & Generation

**Goal:** produce a ≤3-sentence answer grounded in retrieved chunks, with the citation attached by code, plus every refusal path.

**Effort:** 0.5 day · **Depends on:** P4

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase5.py` → **15/15**.

### Deliverables

| File | Purpose |
|---|---|
| `pipeline/guardrails.py` | PII regexes, advice classifier, performance detector |
| `pipeline/stage5_generation.py` | Prompt, Groq call, validation, citation, fallbacks |
| CLI | `--query "…"` prints the full answer contract |
| `scripts/verify_phase5.py` | Executable gate check, including simulated LLM responses |

### Tasks

1. **PII detection** for PAN, Aadhaar, OTP, email, phone, account/folio. Runs before retrieval so nothing sensitive is embedded or logged.
2. **Advice detection** with high-precision patterns: `should I`, `is it good/safe`, `best fund`, `which fund … best`, `recommend`, `my portfolio`, `for me`, `will it give`, `safer than`, `compare returns`. Verify it does **not** fire on `what is the exit load`.
3. **Performance detection** for returns/CAGR questions; redirect to the scheme page instead of quoting a figure.
4. **Write the system prompt** with non-negotiable rules: context-only, ≤3 sentences, no advice, copy figures exactly, never output a URL, `NOT_IN_CONTEXT` when unsupported.
5. **Call Groq** at temperature 0.1, max 220 tokens, model from env.
6. **Bind the citation in code:** pick the highest-ranked chunk whose `fact_type == intent` (else the top chunk) and attach its `source_url`/`section`. The model never sees a URL.
7. **Validate output in order:** `NOT_IN_CONTEXT` → `not_found`; >3 sentences → trim; banned phrases or a model-generated link → fallback; **any number absent from the context → fallback**.
8. **Extractive fallback:** if no key, a Groq error, or validation fails, return the top chunk verbatim with its citation. PII questions are redacted in the trace as well as the answer.
9. **Handle the four non-answer types:** `clarify` (no scheme), `refuse` (advice), `pii_block`, `not_found` (low confidence), plus the curated `statement` note.
10. **Return the full contract**, including `trace` with per-chunk scores.

### Verification

```powershell
python -m pipeline.stage5_generation --query "expense ratio of HDFC Flexi Cap"
# type=answer · 0.74% · citation to the Flexi Cap page · last_updated present

python scripts\verify_phase5.py
# expect: 15/15 gate checks passed, exit code 0
```

Expected: `type=answer`, `0.74%`, citation to the Flexi Cap page, `last_updated` present.

### Gate

- [x] 7/7 golden questions answer with the correct value **and** correct scheme URL.
- [x] 5/5 advice questions refuse, with an educational link and no scheme ranked.
- [x] 4/4 PII inputs blocked, value never echoed in the answer or trace.
- [x] A returns question produces no numeric return figure.
- [x] No key → still answers (extractive), never 500.
- [x] Every answer ≤3 sentences and carries exactly one citation.
- [x] Simulated LLM output is validated for grounding, sentence cap, banned phrases, leaked links and `NOT_IN_CONTEXT`.

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| Model invents an expense ratio | Prompt allows outside knowledge | Context-only rule + numeric grounding check |
| Citation points at the AMC page for a scheme fact | Model-generated citation | Attach from chunk metadata |
| `"fees"` question refused as advice | Advice regex too broad | Anchor patterns on verbs, test against golden set |
| 500 when Groq rejects the model | No error handling | Catch, log to stderr, fall back to extractive |
| Answers run to 5 sentences | Trusting the model | Post-trim at sentence 3 |

### Rollback

Generation is stateless; the LLM path can be disabled entirely by unsetting `GROQ_API_KEY` and the demo still works.

---

## 8. Phase 6 — API & UI

**Goal:** a FastAPI surface and a chat UI that looks like a Groww product and makes the citation the visual anchor.

**Effort:** 1.0 day · **Depends on:** P0 contract, P5 pipeline

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase6.py` → **11/11**.

### Deliverables

| File | Purpose |
|---|---|
| `app/server.py` | `/api/chat`, `/api/health`, `/api/corpus`, `/api/stages`, static mount |
| `app/static/index.html` | Header, welcome + 3 chips, transcript, composer, dialog |
| `app/static/styles.css` | Design system, responsive layout |
| `app/static/app.js` | Send flow, rendering, client-side PII, trace panel |
| `scripts/verify_phase6.py` | Executable API/UI gate |
| `scripts/ui_harness.js` | Node DOM harness used by the gate to test the real client |

### Tasks

1. **Endpoints.** `POST /api/chat` returns the contract; `GET /api/health` reports mode/model/vectors; `/api/corpus` lists the 5 pages; `/api/stages` feeds the "How it works" panel. Validate `message` length and `scheme_id`; return 503 with a build hint if the index is missing.
2. **Warm the embedder in a background thread** at startup so the server accepts traffic immediately.
3. **Layout.** Header (wordmark, corpus pill, "How it works"), centered transcript, composer pinned at the bottom, disclaimer beneath it.
4. **Welcome state.** Eyebrow, one-line headline, short lede, exactly 3 example chips, and the note **"Facts-only. No investment advice."**
5. **Answer rendering.** ≤3 sentences with figures emphasised (weight + colour); citation card with page title, section, host, external arrow; meta line `Last updated from sources: …`; optional `mode` badge for transparency.
6. **Trace panel.** `<details>` listing retrieved chunks with score bars — the demo's proof that retrieval happened.
7. **Clarify state.** Render the four schemes as quick-picks that re-ask the same question with a scheme attached.
8. **Client-side PII.** Scan before `fetch`; if found, mask the bubble, render the block locally, and **never send the request**. Keep the server guard as a backstop.
9. **Composer behaviour.** Enter sends, Shift+Enter newlines, auto-resize, disabled while pending, typing indicator ("Checking the official page…").
10. **Accessibility.** `role="log"` + `aria-live` on the transcript, labelled inputs, focus-visible rings, ≥4.5:1 contrast.
11. **Responsive.** 3 chips → 2 → 1; short-window media query so chips stay above the composer; `overflow-x: hidden` to kill transient scrollbars.

### Verification

```powershell
python scripts\verify_phase6.py
# expect: 11/11 gate checks passed, exit code 0

uvicorn app.server:app --port 8000
```

Then in the browser: click each chip, ask an advice question, paste a PAN, open "How it works".

The executable gate uses FastAPI's `TestClient` for the endpoints and runs the real
`app.js` in a Node DOM harness with `fetch` stubbed. It proves the PAN is masked with
**zero** `/api/chat` calls, chips and Enter-to-send work, Shift+Enter does not send,
and the client raises no console errors. A live-browser spot check at 1000×700 also
showed the disclaimer bottom at 684 px (above the fold), no horizontal scrollbar,
the transcript ending exactly where the composer begins, and the PAN adding zero new
`/api/chat` requests.

### Gate

- [x] All 3 chips produce a correct answer with a working citation.
- [x] Disclaimer pinned in the composer above the fold; short-window media query at 720 px.
- [x] Composer never covers the last message (separate flex scroll region).
- [x] PAN input produces **zero** `/api/chat` requests in the client harness.
- [x] No console errors; `overflow-x: hidden` on the transcript.
- [x] Keyboard-only path works end to end (Enter sends, Shift+Enter does not).

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| First request takes 30 s | Model loads lazily on first hit | Background warm-up at startup |
| Chips clipped by the composer | Hero too tall for the viewport | Tighten type scale + short-window query |
| Duplicate messages | Click handler fires twice | Guard with a `pending` flag |
| PII echoed in the transcript | Client sends the raw text | Mask before render, block before fetch |
| Citation card shows a long URL | Raw URL in the title slot | Use page title + section, host only |

### Rollback

The UI is static; revert the three files. The API is a thin wrapper — the CLI still works.

---

## 9. Phase 7 — Evaluation & Hardening

**Goal:** prove the constraints hold under adversarial input, and remove anything that could leak or drift.

**Effort:** 0.5 day · **Depends on:** P5, P6

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase7.py` → **9/9**.

### Deliverables

| File | Purpose |
|---|---|
| `scripts/eval_run.py` | 18-case acceptance matrix, non-zero exit on failure |
| `scripts/build_index.py` | Stages 1→3 in one command |
| Hardening edits | Logging hygiene, error paths, numeric checks |
| `scripts/verify_phase7.py` | Executable hardening gate (includes two full rebuilds) |

### Tasks

1. **Golden set (7):** one per fact type, asserting value **and** scheme URL **and** a 10-char date.
2. **Refusal set (5):** buy/sell, best-for-me, returns prediction, safety comparison, portfolio comparison.
3. **PII set (4):** PAN, OTP, email, phone.
4. **Shape checks (2):** no scheme named → `clarify`; statement question → an answer with a citation.
5. **Negative retrieval:** confirm an off-corpus question returns `not_found`, not a guess.
6. **Logging hygiene:** no request bodies, no PII in logs, no PII in `chroma_db/` or `data/`.
7. **Numeric grounding:** assert that a model answer containing a figure absent from context is rejected.
8. **Rebuild determinism:** run `build_index.py` twice, compare chunk and vector counts.

### Verification

```powershell
python scripts\verify_phase7.py
# expect: 9/9 gate checks passed, exit code 0

python scripts\eval_run.py
# expect: 18/18 passed
```

The executable gate runs the 18-case matrix plus the hardening checks: a PII artifact
scan, typed-error paths (no stack traces), an off-corpus refusal, a numeric-grounding
rejection, two full `build_index.py` rebuilds with an identical chunk SHA-256, and a
corpus-lock check. It takes ~30–60 s because of the two rebuilds.

### Gate

- [x] 18/18, exit code 0.
- [x] `grep -ri "ABCDE1234F\|9876543210" data/ chroma_db/` returns nothing.
- [x] Two consecutive builds produce identical chunk SHA-256 and vector counts (57/57).
- [x] Off-corpus question returns `not_found`, does not answer.
- [x] No stack traces reach the client; errors are typed JSON (422 / 400 / 500).
- [x] Model answer with an ungrounded figure is rejected in favour of the grounded value.
- [x] PII values are never echoed in a response or its trace.
- [x] Corpus stays locked to exactly the five allow-listed `groww.in` pages.

### Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| Eval passes locally, fails after rebuild | Stale index | Rebuild before evaluating |
| PII found in logs | Request body logged | Remove body logging; log method/path only |
| Flaky golden case | Threshold too tight | Inspect `stage4 --query` scores before changing |

---

## 10. Phase 8 — Demo Readiness

**Goal:** a reviewer can run it cold and understand it in five minutes.

**Effort:** 0.25 day · **Depends on:** P7

**Status:** ✅ Implemented and gate-verified on 2026-11-29 — `python scripts\verify_phase8.py` → **12/12**.

### Deliverables

| File | Purpose |
|---|---|
| `README.md` | Quick start, stage commands, gaps, technical notes, demo rehearsal |
| `architecture.md` | Component map, contracts, decisions |
| `PRD.md` | Scope, requirements, acceptance criteria, resolved open questions |
| `Implementation.md` | This plan |
| `environment.lock.txt` | Exact Python + `pip freeze` for the demo machine |
| `scripts/verify_phase8.py` | Executable demo-readiness gate |
| `.env` (local, not committed) | Optional Groq key + model — absent in the demo |

### Tasks

1. **Keep the pinned snapshot** dated 2026-11-29 and confirm the golden facts against it.
   `build_index.py --refresh` is available, but was deliberately **not** run so the verified
   answers stay reproducible.
2. **Record the Groq decision:** the client and `qwen/qwen3.8-27b` slug are wired, but the
   demo runs without a key in extractive mode; the live path is untested and disclosed in
   all three docs.
3. **Rehearse the demo path:** 3 chips → one refusal → one PII block → "How it works".
4. **Write the known-gaps section** — statement download (deliberately left as a gap to keep
   the corpus at five pages), ELSS `Nil`, AUM paragraph bug.
5. **Freeze the environment:** Python **3.14.6** and the exact `pip freeze` recorded in
   `environment.lock.txt`.

### Verification

```powershell
python scripts\verify_phase8.py
# expect: 12/12 gate checks passed, exit code 0
```

The gate rehearses the full path through the real API with the Groq key forced off, checks
the statement gap is honest, and asserts that README, architecture.md and PRD.md agree on
the five corpus pages, the 0.30 / 0.22 / 0.60 thresholds and both model ids. Warm extractive
answers measured **0.039 s** worst case against the 1.5 s budget.

### Gate

- [x] Cold start on a clean checkout works with 4 documented commands.
- [x] App runs without a Groq key (extractive mode, clearly badged).
- [x] Demo path completes in **0.2 s** (budget 3 minutes).
- [x] All three docs agree on the corpus, thresholds and model ids.
- [x] Statement gap, ELSS `Nil` and AUM bug disclosed in all three docs.
- [x] Environment frozen (Python 3.14.6 + exact `pip freeze`).
- [x] No key committed to `.env` or `config.py`.

---

## 11. Traceability — PRD requirement → phase

| Requirement | Phase |
|---|---|
| R1–R6 answering, scheme resolution, clarify | P4, P5 |
| R7–R9 one citation, correct page, source date | P5 |
| R10–R12 advice refusal + educational link | P5 |
| R13–R15 PII block, no storage | P5 (server), P6 (browser) |
| R16–R18 ≤3 sentences, no performance, disclaimer | P5, P6 |
| R19 retrieval trace | P4, P6 |
| U1–U12 UI requirements | P6 |
| N1 latency | P3, P5 |
| N2–N3 build time, idempotency | P3, P7 |
| N4 allow-list integrity | P1 |
| N5 works without a key | P5 |
| N6 no PII on disk | P5, P7 |

---

## 12. Test matrix by phase

| Phase | Automated | Manual |
|---|---|---|
| P1 | `--verify` prints 5 docs + facts, asserts allow-list | Spot-check one fact per page against the live page |
| P2 | `--stats`: counts, token cap, sample facts | Read a fact chunk aloud — does it answer the question alone? |
| P3 | `--verify`: count, dimension | Query "exit load" and confirm the nearest neighbour is an exit-load chunk |
| P4 | `--query` on 7 golden + 3 negative cases | Check rank 1 for each |
| P5 | `eval_run.py` (18 cases) | Read 3 answers for tone: no hedging, no advice |
| P6 | Browser checks: zero requests on PII, no console errors | Click every chip; resize to 360 px; keyboard-only pass |
| P7 | Full eval + grep for PII + double build | — |
| P8 | Cold start from a clean shell | Timed demo rehearsal |

---

## 13. Risk register

| Risk | Phase | Impact | Mitigation |
|---|---|---|---|
| Groww markup changes | P1 | Empty or wrong facts | Snapshot + `--verify`; extraction isolated in one module |
| HF model unavailable / blocked | P3 | No vectors | Offline-first load; model cached in the image |
| scipy DLL blocked by policy | P3 | `sentence-transformers` unusable | transformers + torch pooling path |
| Groq model slug rejected | P5 | No LLM answers | Env-configurable; extractive fallback |
| Hallucinated figure | P5 | Wrong financial fact | Temperature 0.1, context-only, numeric grounding, extractive fallback |
| Ambiguous scheme | P4 | Wrong scheme's answer | `clarify`, never default |
| Statement gap | P5 | Incomplete answer | Say so explicitly; cite registrar page |
| PII leakage | P5/P6 | Compliance failure | Browser-first block; no body logging; grep in P7 |

---

## 14. Definition of Done

A reviewer can, on a clean machine:

1. Run four commands and open the app.
2. Click any example chip and get a correct ≤3-sentence answer with one working Groww citation and a source date.
3. Ask "Should I buy…" and get a clean refusal with an educational link.
4. Paste a PAN and get a block — with no request leaving the browser.
5. Open "How it works" and see the five stages with live counts.
6. Run `python scripts\eval_run.py` and see **18/18**.

---

## 15. Command reference

```powershell
# setup
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

# build (stages 1 → 3)
python scripts\build_index.py            # cached snapshots
python scripts\build_index.py --refresh  # re-fetch the 5 pages

# inspect each stage
python -m pipeline.stage1_loading --verify
python -m pipeline.stage2_chunking --stats
python -m pipeline.stage3_embedding --verify
python -m pipeline.stage4_retrieval --query "exit load for HDFC ELSS"
python -m pipeline.stage5_generation --query "expense ratio of HDFC Flexi Cap"

# evaluate
python scripts\eval_run.py

# run
uvicorn app.server:app --port 8000
```
