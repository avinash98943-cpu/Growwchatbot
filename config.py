"""Central configuration for the Groww MF FAQ assistant.

Every stage reads from here so the corpus, thresholds and model are defined once.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

# ---------------------------------------------------------------- paths
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
CHROMA_DIR = ROOT / "chroma_db"

DOCS_PATH = PROCESSED_DIR / "documents.jsonl"
CHUNKS_PATH = PROCESSED_DIR / "chunks.jsonl"

# ---------------------------------------------------------------- RAG config
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
EMBEDDING_MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
EMBED_DIM = 384
COLLECTION_NAME = "hdfc_mf_faq"

CHUNK_TARGET_TOKENS = 350
CHUNK_MAX_TOKENS = 600
CHUNK_OVERLAP_SENTENCES = 1

TOP_K = 8
TOP_N = 4
# Cosine similarity gate. Below this we say "not on the listed pages" instead of guessing.
MIN_SIMILARITY = 0.30
# Facts are short strings and score lower than prose, so they get a softer gate.
MIN_SIMILARITY_FACT = 0.22
# When a question names neither a scheme nor a fact type, there is no anchor to
# separate "AUM of HDFC Mutual Fund" from "the fund manager's education", so it
# must clear a higher absolute bar before we call it confident.
MIN_SIMILARITY_UNANCHORED = 0.60

# ---------------------------------------------------------------- LLM config
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b").strip()
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip()
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.1"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "220"))

MAX_ANSWER_SENTENCES = 3
MAX_MESSAGE_CHARS = 500

# ---------------------------------------------------------------- corpus
# Exactly the five pages in the brief. Nothing else is fetched, ever.
SCHEMES: list[dict] = [
    {
        "id": "hdfc-large-cap",
        "name": "HDFC Large Cap Fund Direct Growth",
        "short": "Large Cap",
        "category": "large_cap",
        "url": "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
        "aliases": ["large cap", "largecap", "large-cap", "hdfc large cap"],
    },
    {
        "id": "hdfc-flexi-cap",
        "name": "HDFC Flexi Cap Direct Plan Growth",
        "short": "Flexi Cap",
        "category": "flexi_cap",
        "url": "https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth",
        "aliases": ["flexi cap", "flexicap", "flexi-cap", "flexi", "hdfc equity fund", "equity fund"],
    },
    {
        "id": "hdfc-elss",
        "name": "HDFC ELSS Tax Saver Fund Direct Plan Growth",
        "short": "ELSS Tax Saver",
        "category": "elss",
        "url": "https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth",
        "aliases": ["elss", "tax saver", "tax saving", "taxsaver", "elss tax saver"],
    },
    {
        "id": "hdfc-mid-cap",
        "name": "HDFC Mid Cap Fund Direct Growth",
        "short": "Mid Cap",
        "category": "mid_cap",
        "url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        "aliases": ["mid cap", "midcap", "mid-cap", "hdfc mid cap"],
    },
]

AMC_DOC = {
    "id": "hdfc-amc",
    "name": "HDFC Mutual Fund",
    "short": "HDFC Mutual Fund",
    "category": "amc",
    "url": "https://groww.in/mutual-funds/amc/hdfc-mutual-funds",
    "aliases": ["hdfc mutual fund", "hdfc amc", "hdfc fund house"],
}

ALL_DOCS = [AMC_DOC, *SCHEMES]
ALLOWED_URLS = {d["url"] for d in ALL_DOCS}
SCHEME_BY_ID = {d["id"]: d for d in ALL_DOCS}

# Educational links used when refusing advice. Deliberately general, never a product page.
EDUCATIONAL_LINK = {
    "title": "Groww — Mutual Funds: how they work",
    "url": "https://groww.in/mutual-funds",
}

# ---------------------------------------------------------------- fact vocabulary
FACT_LABELS = {
    "expense ratio": "Expense ratio",
    "min. for sip": "Minimum SIP",
    "min. for 1st investment": "Minimum first investment",
    "min. for 2nd investment": "Minimum additional investment",
    "fund size (aum)": "Fund size (AUM)",
    "nav": "NAV",
    "rating": "Rating",
}

# Query keywords -> canonical fact type. Used for intent detection and chunk boosting.
FACT_INTENTS = {
    "expense_ratio": ["expense ratio", "expense", "ter", "total expense", "fees", "fee", "charges", "cost"],
    "exit_load": ["exit load", "exit-load", "exit", "redemption charge", "penalty", "early exit", "withdraw"],
    "min_sip": ["minimum sip", "min sip", "sip", "minimum investment", "lumpsum", "lump sum", "first investment", "monthly"],
    "lock_in": ["lock in", "lock-in", "lockin", "locking", "3 years", "three years", "elss lock"],
    "riskometer": ["riskometer", "risk", "risky", "risk level", "volatility"],
    "benchmark": ["benchmark", "index", "tracking", "tracks"],
    "statement": ["statement", "capital gain", "capital gains", "download", "tax statement", "26as", "folio"],
}

INTENT_SECTION_HINTS = {
    "expense_ratio": ["expense"],
    "exit_load": ["exit load"],
    "min_sip": ["minimum investment"],
    "lock_in": ["lock-in", "lock in", "elss"],
    "riskometer": ["risk"],
    "benchmark": ["benchmark"],
    "statement": ["fund house", "registrar"],
}
