"""Vercel entrypoint: exposes the FastAPI app. All routes are rewritten here by vercel.json."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("EMBEDDER", "numpy")

from app.server import app as _fastapi_app  # noqa: E402


class _PathFix:
    """Restore the user-facing path when the platform hands us the rewrite target."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "/")
            if b"__scope=1" in scope.get("query_string", b""):
                import json

                body = json.dumps(
                    {"path": path, "raw_path": str(scope.get("raw_path")), "qs": scope.get("query_string", b"").decode(),
                     "headers": {k.decode(): v.decode() for k, v in scope["headers"]}}
                ).encode()
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body})
                return
            if path.startswith("/api/index"):
                scope = dict(scope, path=path[len("/api/index"):] or "/")
        await self.inner(scope, receive, send)


app = _PathFix(_fastapi_app)
