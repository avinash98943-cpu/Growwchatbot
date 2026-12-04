"""Vercel entrypoint: exposes the FastAPI app. All routes are rewritten here by vercel.json."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("EMBEDDER", "numpy")

from app.server import app  # noqa: E402,F401
