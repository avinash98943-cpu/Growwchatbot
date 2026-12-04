"""Phase 7 gate — verify Evaluation & Hardening before demo readiness.

    python scripts\\verify_phase7.py

Checks every item in Implementation.md §9 (Phase 7 — Evaluation & Hardening):

* the 18-case acceptance matrix passes with exit code 0
* no test PII values leaked into data/ or chroma_db/
* no request bodies are logged
* API errors are typed JSON with no stack trace or internal detail
* an off-corpus question returns `not_found`, never an answer
* a model answer with an ungrounded figure is rejected
* two consecutive full builds produce identical chunks and vector counts
* the corpus stays locked to exactly the five allow-listed URLs
* PII values are never echoed in an answer or its trace

Two real index rebuilds are performed, so this gate takes ~30–60 s.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import pipeline.stage5_generation as gen  # noqa: E402
from app.server import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pipeline.stage3_embedding import get_client  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []
CLIENT = TestClient(app)

PII_VALUES = ["ABCDE1234F", "482913", "name@example.com", "9876543210"]


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


@contextlib.contextmanager
def mocked_llm(text: str):
    old_key, old_fn = config.GROQ_API_KEY, gen._call_groq
    config.GROQ_API_KEY = "test-key"
    gen._call_groq = lambda question, context: text
    try:
        yield
    finally:
        config.GROQ_API_KEY, gen._call_groq = old_key, old_fn


def chunk_state() -> tuple[str, int]:
    raw = config.CHUNKS_PATH.read_bytes()
    rows = [line for line in raw.decode("utf-8").splitlines() if line.strip()]
    return hashlib.sha256(raw).hexdigest(), len(rows)


# ---------------------------------------------------------------- checks
def acceptance_matrix() -> str:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "eval_run.py")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, (proc.stderr or proc.stdout)[-800:]
    assert "18/18 passed" in proc.stdout, proc.stdout[-800:]
    return "18/18, exit 0"


def pii_absent_from_artifacts() -> str:
    roots = [ROOT / "data", ROOT / "chroma_db"]
    hits: list[str] = []
    for base in roots:
        assert base.exists(), f"{base.name}/ missing"
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            blob = path.read_bytes()
            if any(value.encode() in blob for value in PII_VALUES):
                hits.append(str(path.relative_to(ROOT)))
    assert not hits, f"PII found in {hits}"
    return f"0 hits across data/ + chroma_db/ for {len(PII_VALUES)} values"


def no_request_logging() -> str:
    server_src = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    assert "logging" not in server_src.lower(), "server imports logging"
    assert not re.search(r"print\([^)]*request", server_src), "server prints a request"
    assert not re.search(r"print\([^)]*question", server_src), "server prints a question"
    return "no request body or question logging"


def typed_errors() -> str:
    bad_json = CLIENT.post(
        "/api/chat", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert bad_json.status_code == 422, bad_json.status_code
    assert isinstance(bad_json.json()["detail"], list), bad_json.json()

    empty = CLIENT.post("/api/chat", json={"message": "  "})
    assert empty.status_code == 400 and isinstance(empty.json()["detail"], str), empty.json()

    original = gen.answer
    import app.server as server

    def explode(question: str, scheme_id: str | None = None) -> dict:
        raise ValueError("internal secret detail")

    server.answer = explode
    try:
        internal = CLIENT.post("/api/chat", json={"message": "expense ratio"})
    finally:
        server.answer = original
    assert internal.status_code == 500, internal.status_code
    detail = internal.json()["detail"]
    assert detail == "Pipeline error: ValueError", detail
    assert "Traceback" not in detail and "internal secret" not in detail, detail
    return "422 / 400 / 500 typed JSON, no traceback or internals"


def off_corpus() -> str:
    result = gen.answer("what is the fund manager's education?")
    assert result["type"] == "not_found", f"type is {result['type']}"
    assert result["refusal_reason"] == "low_confidence", result["refusal_reason"]
    assert "couldn't find" in result["answer"].lower(), result["answer"]
    return "not_found · low_confidence · no guess"


def numeric_grounding() -> str:
    with mocked_llm("The expense ratio is 9.99%."):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert result["mode"] == "extractive", f"mode is {result['mode']}"
    assert "9.99" not in result["answer"], result["answer"]
    assert "0.74%" in result["answer"], result["answer"]
    return "ungrounded 9.99% rejected, grounded value restored"


def rebuild_determinism() -> str:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT), "HF_HUB_OFFLINE": "1"}
    states = [chunk_state()]
    for _ in range(2):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "build_index.py")],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert proc.returncode == 0, (proc.stderr or proc.stdout)[-1000:]
        states.append(chunk_state())

    assert states[0] == states[1] == states[2], f"chunk states differ: {states}"
    chunks = states[-1][1]
    manifest = json.loads((config.PROCESSED_DIR / "index_manifest.json").read_text(encoding="utf-8"))
    assert manifest.get("chunks") == chunks, manifest
    count = get_client().get_collection(config.COLLECTION_NAME).count()
    assert count == chunks, f"{count} vectors vs {chunks} chunks"
    return f"2 builds · identical SHA-256 · {chunks} chunks == {count} vectors"


def corpus_lock() -> str:
    rows = [
        json.loads(line)
        for line in config.DOCS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    urls = {row["url"] for row in rows}
    assert urls == config.ALLOWED_URLS, f"corpus drift: {urls ^ config.ALLOWED_URLS}"
    assert len(rows) == len(config.ALLOWED_URLS) == 5, len(rows)
    assert all(url.startswith("https://groww.in/") for url in urls), urls
    return "exactly 5 allow-listed groww.in pages"


def pii_never_echoed() -> str:
    questions = [
        "My PAN is ABCDE1234F, check my folio",
        "OTP 482913 - verify my account",
        "Send the statement to name@example.com",
        "Call me on 9876543210",
    ]
    for question, secret in zip(questions, PII_VALUES):
        blob = json.dumps(gen.answer(question), ensure_ascii=False)
        assert secret.lower() not in blob.lower(), f"{secret} echoed"
    return "4/4 responses free of the submitted value"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 7 · EVALUATION & HARDENING — gate checks\n")
    run("18-case acceptance matrix", acceptance_matrix)
    run("no PII in data/ or chroma_db/", pii_absent_from_artifacts)
    run("no request logging", no_request_logging)
    run("typed errors, no stack traces", typed_errors)
    run("off-corpus question does not answer", off_corpus)
    run("numeric grounding rejects inventions", numeric_grounding)
    run("two builds are deterministic", rebuild_determinism)
    run("corpus locked to 5 pages", corpus_lock)
    run("PII never echoed in a response", pii_never_echoed)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 8.")
        return 1
    print("Phase 7 complete. Next: Phase 8 — Demo Readiness.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
