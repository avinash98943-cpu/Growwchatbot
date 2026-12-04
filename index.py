"""Vercel entrypoint: exposes the FastAPI app. Vercel zero-config detects `app` here."""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("EMBEDDER", "numpy")

from app.server import app as _fastapi_app  # noqa: E402


app = _fastapi_app
