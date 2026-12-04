"""Phase 6 gate — verify the API and UI before starting hardening.

    python scripts\\verify_phase6.py

Checks every item in Implementation.md §8 (Phase 6 — API & UI):

* all three chips answer correctly with a working citation
* health / corpus / stages endpoints expose the real artifacts
* request validation and the missing-index 503 hint work
* the embedder is warmed in a background thread
* the disclaimer sits in the composer, and the transcript is a separate
  scrolling region, so the composer cannot cover the last message
* the browser client blocks PAN locally (zero /api/chat requests), wires chips
  and Enter-to-send, ignores Shift+Enter, and raises no console errors

The browser-side checks run app.js in Node against a minimal DOM harness
(`scripts/ui_harness.js`) with fetch stubbed, so no browser or key is needed.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.server as server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

STATIC = ROOT / "app" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "styles.css").read_text(encoding="utf-8")
JS = (STATIC / "app.js").read_text(encoding="utf-8")
SERVER_SRC = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
CLIENT = TestClient(server.app)

RESULTS: list[tuple[bool, str, str]] = []

FLEXI = "hdfc-equity-fund-direct-growth"
ELSS = "hdfc-elss-tax-saver-fund-direct-plan-growth"
MID = "hdfc-mid-cap-fund-direct-growth"
EXPECTED_CHIPS = {
    "Expense ratio of HDFC Flexi Cap?": ("0.74%", FLEXI),
    "ELSS lock-in period?": ("3-year", ELSS),
    "Minimum SIP for HDFC Mid Cap Fund?": ("₹100", MID),
}


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


# ---------------------------------------------------------------- checks
def static_files() -> str:
    for path in ("/", "/static/app.js", "/static/styles.css"):
        response = CLIENT.get(path)
        assert response.status_code == 200, f"{path} -> {response.status_code}"
    assert "Groww · Mutual Fund Facts" in HTML
    return "index.html, app.js, styles.css served"


def welcome_and_accessibility() -> str:
    required_html = [
        "HDFC MUTUAL FUND · OFFICIAL PAGES",
        "Ask about HDFC Mutual&nbsp;Fund schemes.",
        "Facts-only. No investment advice.",
        'role="log"',
        'aria-live="polite"',
        '<label class="sr-only" for="input">',
        'aria-labelledby="howTitle"',
        'id="stages"',
        'id="composerNote"',
    ]
    missing = [item for item in required_html if item not in HTML]
    assert not missing, f"missing markup: {missing}"
    assert HTML.count('data-question="') == 3, "welcome must show exactly 3 chips"
    assert ":focus-visible" in CSS, "missing focus-visible ring"
    return "3 chips · labelled input · aria-live log · focus ring"


def chip_answers() -> str:
    questions = re.findall(r'data-question="([^"]+)"', HTML)
    assert set(questions) == set(EXPECTED_CHIPS), f"unexpected chips: {questions}"
    for question in questions:
        expected, slug = EXPECTED_CHIPS[question]
        response = CLIENT.post("/api/chat", json={"message": question})
        assert response.status_code == 200, f"{question} -> HTTP {response.status_code}"
        data = response.json()
        assert data["type"] == "answer", f"{question} -> {data['type']}"
        assert expected.lower() in data["answer"].lower(), f"{question} -> {data['answer']}"
        assert slug in data["citation"]["url"], f"{question} -> {data['citation']}"
        assert len(data["last_updated"]) == 10, data["last_updated"]
    return f"{len(questions)}/{len(questions)} chips answer with the right URL"


def endpoint_contract() -> str:
    chunks = [
        json.loads(line)
        for line in (ROOT / "data" / "processed" / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    health = CLIENT.get("/api/health").json()
    assert health["status"] == "ok", health
    assert health["vectors"] == len(chunks), f"{health['vectors']} vectors vs {len(chunks)} chunks"
    assert health["dimension"] == 384, health
    assert health["documents"] == 5, health
    assert health["mode"] in {"llm", "extractive"}, health

    corpus = CLIENT.get("/api/corpus").json()
    assert len(corpus["documents"]) == 5, corpus
    for doc in corpus["documents"]:
        assert doc["url"].startswith("https://groww.in/"), doc
        assert isinstance(doc["facts"], int) and doc["facts"] > 0, doc

    stages = CLIENT.get("/api/stages").json()["stages"]
    assert [stage["n"] for stage in stages] == [1, 2, 3, 4, 5], stages
    assert [stage["name"] for stage in stages] == [
        "Loading", "Chunking", "Embedding", "Retrieval", "Generation"
    ], stages
    assert all(stage["metric"] and stage["detail"] for stage in stages), stages
    return f"{health['vectors']} vectors · 5 pages · 5 stages"


def request_validation() -> str:
    cases = [
        ({"message": "   "}, 400),
        ({"message": "x" * 501}, (400, 422)),
        ({"message": "expense ratio", "scheme_id": "nope"}, 400),
    ]
    for payload, expected in cases:
        response = CLIENT.post("/api/chat", json=payload)
        valid = response.status_code == expected if isinstance(expected, int) else response.status_code in expected
        assert valid, f"{str(payload)[:40]}... -> {response.status_code}"
    ok = CLIENT.post("/api/chat", json={"message": "expense ratio", "scheme_id": "hdfc-elss"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["trace"]["scheme"] == "hdfc-elss", ok.json()
    return "empty, oversized and unknown-scheme inputs rejected"


def missing_index_hint() -> str:
    original = server.answer

    def missing(question: str, scheme_id: str | None = None) -> dict:
        raise FileNotFoundError("chroma_db")

    server.answer = missing
    try:
        response = CLIENT.post("/api/chat", json={"message": "expense ratio of HDFC ELSS"})
    finally:
        server.answer = original
    assert response.status_code == 503, response.status_code
    assert "stage3_embedding" in response.json()["detail"], response.json()
    return "HTTP 503 with rebuild command"


def no_request_logging() -> str:
    assert "logging" not in SERVER_SRC.lower(), "server imports a logger"
    assert not re.search(r"print\([^)]*request", SERVER_SRC), "server prints a request"
    assert "answer(request.message, scheme_id=request.scheme_id)" in SERVER_SRC
    return "no request bodies logged"


def background_warmup() -> str:
    assert "threading.Thread(target=warm, daemon=True).start()" in SERVER_SRC, "no warm-up thread"
    assert "get_embedder()" in SERVER_SRC, "warm-up does not load the embedder"
    return "daemon warm-up at startup"


def layout_contract() -> str:
    assert re.search(r"body\s*\{[^}]*display:\s*flex[^}]*flex-direction:\s*column", CSS, re.S), (
        "body is not a flex column"
    )
    assert re.search(
        r"\.transcript\s*\{[^}]*flex:\s*1 1 auto[^}]*overflow-y:\s*auto[^}]*overflow-x:\s*hidden",
        CSS,
        re.S,
    ), "transcript is not an independent scroll region"
    assert re.search(r"\.composer-wrap\s*\{[^}]*flex:\s*none", CSS, re.S), "composer can be squashed"
    assert re.search(r"@media\s*\(max-height:\s*7[0-2]\dpx\)", CSS), "no short-window media query"
    composer_at = HTML.index('class="composer-wrap"')
    disclaimer_at = HTML.index('id="composerNote"')
    dialog_at = HTML.index("<dialog")
    assert composer_at < disclaimer_at < dialog_at, "disclaimer is outside the pinned composer"
    assert ".disclaimer" in CSS, "no disclaimer styling"
    return "disclaimer pinned in composer · transcript scrolls separately"


def citation_ui() -> str:
    required = [
        "card.href = citation.url",
        'card.target = "_blank"',
        'card.rel = "noopener noreferrer"',
        "cite-title",
        "cite-sub",
        "hostOf(citation.url)",
        "Last updated from sources:",
        'el("details", "trace")',
        "extractive demo",
    ]
    missing = [item for item in required if item not in JS]
    assert not missing, f"missing UI contract: {missing}"
    assert re.search(r"hostname\.replace\([^)]*www", JS), "citation shows the raw URL"
    return "title + section + host · trace panel · mode badge"


def client_behaviour() -> str:
    node = "node"
    env = {
        **os.environ,
        "APP_JS": str(STATIC / "app.js"),
        "INDEX_HTML": str(STATIC / "index.html"),
    }
    proc = subprocess.run(
        [node, str(ROOT / "scripts" / "ui_harness.js")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, (proc.stderr or proc.stdout).strip()[-500:]
    data = json.loads(proc.stdout)
    assert data["chipQuestions"] == list(EXPECTED_CHIPS), data["chipQuestions"]
    assert data["healthCalls"] >= 1, "boot never fetched /api/health"
    assert data["piiCalls"] == 0, f"PAN triggered {data['piiCalls']} /api/chat calls"
    assert data["masked"], "PAN was echoed in the transcript"
    assert data["neverSent"], "client did not say the message was never sent"
    assert data["chipDelta"] == 1, f"chip sent {data['chipDelta']} requests"
    assert data["chipMessage"] == list(EXPECTED_CHIPS)[0], data["chipMessage"]
    assert data["keyDelta"] == 1, "Enter did not send"
    assert data["shiftDelta"] == 0, "Shift+Enter sent a message"
    assert data["errors"] == [], f"console errors: {data['errors']}"
    return "PAN 0 requests · chip 1 · Enter 1 · Shift+Enter 0 · 0 errors"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 6 · API & UI — gate checks\n")
    run("static assets served", static_files)
    run("welcome + accessibility markup", welcome_and_accessibility)
    run("3 chips answer with citations", chip_answers)
    run("health / corpus / stages endpoints", endpoint_contract)
    run("request validation", request_validation)
    run("missing index -> 503 hint", missing_index_hint)
    run("no request bodies logged", no_request_logging)
    run("background embedder warm-up", background_warmup)
    run("disclaimer + composer layout", layout_contract)
    run("citation card rendering", citation_ui)
    run("browser-side client behaviour", client_behaviour)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 7.")
        return 1
    print("Phase 6 complete. Next: Phase 7 — Evaluation & Hardening.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
