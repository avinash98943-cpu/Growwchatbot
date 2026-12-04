"""FastAPI surface for the Groww MF FAQ assistant.

Endpoints
    POST /api/chat     -> answer contract JSON
    GET  /api/health   -> mode, model, index stats
    GET  /api/corpus   -> the five allow-listed documents
    GET  /api/stages   -> per-stage stats for the "how it works" panel
    GET  /             -> the chat UI

Run:
    uvicorn app.server:app --reload --port 8000
"""
from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import config
from pipeline.stage5_generation import answer, llm_available

STATIC_DIR = config.ROOT / "app" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Warm the embedder in a background thread: the API accepts traffic at once and
    # the first question is not the one that pays the model-load cost.
    def warm() -> None:
        try:
            from pipeline.embedder import get_embedder

            get_embedder()
            print(f"[startup] embedder ready · llm={'on' if llm_available() else 'extractive fallback'}")
        except Exception as exc:  # noqa: BLE001
            print(f"[startup] embedder failed to load: {exc}")

    threading.Thread(target=warm, daemon=True).start()
    yield


app = FastAPI(title="Groww Mutual Fund Facts", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=config.MAX_MESSAGE_CHARS)
    scheme_id: str | None = None


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/chat")
def chat(request: ChatRequest) -> dict:
    if not request.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    if request.scheme_id and request.scheme_id not in config.SCHEME_BY_ID:
        raise HTTPException(status_code=400, detail="Unknown scheme id.")
    try:
        return answer(request.message, scheme_id=request.scheme_id)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail="Vector index missing. Run: python -m pipeline.stage3_embedding",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Pipeline error: {type(exc).__name__}") from exc


def _manifest() -> dict:
    path = config.PROCESSED_DIR / "index_manifest.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def _documents() -> list[dict]:
    if not config.DOCS_PATH.exists():
        return []
    return [json.loads(l) for l in config.DOCS_PATH.read_text(encoding="utf-8").splitlines() if l]


@app.get("/api/health")
def health() -> dict:
    manifest = _manifest()
    return {
        "status": "ok" if manifest else "index_missing",
        "mode": "llm" if llm_available() else "extractive",
        "model": config.GROQ_MODEL if llm_available() else config.EMBEDDING_MODEL,
        "embedding_model": config.EMBEDDING_MODEL,
        "dimension": manifest.get("dimension", config.EMBED_DIM),
        "vectors": manifest.get("chunks", 0),
        "built_at": manifest.get("built_at"),
        "documents": len(_documents()),
    }


@app.get("/api/corpus")
def corpus() -> dict:
    docs = _documents()
    return {
        "amc": "HDFC Mutual Fund",
        "documents": [
            {
                "id": d["doc_id"],
                "name": d["scheme_name"],
                "short": d["short_name"],
                "category": d["category"],
                "url": d["url"],
                "fetched_at": d["fetched_at"],
                "facts": len(d["facts"]),
            }
            for d in docs
        ],
    }


@app.get("/api/stages")
def stages() -> dict:
    docs = _documents()
    chunks = 0
    facts = 0
    if config.CHUNKS_PATH.exists():
        rows = [json.loads(l) for l in config.CHUNKS_PATH.read_text(encoding="utf-8").splitlines() if l]
        chunks = len(rows)
        facts = sum(1 for r in rows if r["metadata"]["chunk_type"] == "fact")
    manifest = _manifest()
    return {
        "stages": [
            {
                "n": 1,
                "name": "Loading",
                "detail": f"{len(docs)} official pages, cleaned and sectioned",
                "metric": f"{len(docs)} docs",
            },
            {
                "n": 2,
                "name": "Chunking",
                "detail": "Section-aware, fact-block-atomic, context-prefixed",
                "metric": f"{chunks} chunks · {facts} facts",
            },
            {
                "n": 3,
                "name": "Embedding",
                "detail": f"{config.EMBEDDING_MODEL} · {config.EMBED_DIM}-d · cosine in ChromaDB",
                "metric": f"{manifest.get('chunks', 0)} vectors",
            },
            {
                "n": 4,
                "name": "Retrieval",
                "detail": (
                    f"Scheme filter · top-{config.TOP_K} → {config.TOP_N} · "
                    f"gates {config.MIN_SIMILARITY:.2f}/"
                    f"{config.MIN_SIMILARITY_FACT:.2f}/"
                    f"{config.MIN_SIMILARITY_UNANCHORED:.2f}"
                ),
                "metric": "cosine + fact boost",
            },
            {
                "n": 5,
                "name": "Generation",
                "detail": f"Grounded prompt · ≤{config.MAX_ANSWER_SENTENCES} sentences · citation from metadata",
                "metric": "llm" if llm_available() else "extractive",
            },
        ]
    }
