"""STAGE 1 — LOADING.

Fetches the five allow-listed Groww pages (or reuses the cached snapshot),
strips page chrome, segments the content into sections, and extracts atomic
facts (label -> value) that later stages turn into chunks.

Run:
    python -m pipeline.stage1_loading            # build (uses cache when present)
    python -m pipeline.stage1_loading --refresh  # re-fetch all five pages
    python -m pipeline.stage1_loading --verify   # print what was loaded
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

import config
from pipeline.normalize import clean_text, looks_like_value

# Corporate proxies that MITM TLS need the Windows trust store.
try:  # pragma: no cover - environment specific
    import truststore

    truststore.inject_into_ssl()
except Exception:  # pragma: no cover
    pass

NOISE_TAGS = ("script", "style", "noscript", "svg", "button", "form", "iframe")
INLINE_TAGS = {
    "span", "b", "strong", "i", "em", "a", "sup", "sub", "br", "small", "mark", "u", "abbr",
}

# Section headings observed on the five pages (exact casing keeps the glossary
# entry "Exit load" distinct from the real "Exit Load" section).
HEADINGS = {
    "Minimum investments",
    "Understand terms",
    "Returns and rankings",
    "Exit Load",
    "Exit load, stamp duty and tax",
    "Compare similar funds",
    "Fund management",
    "Investment Objective",
    "Scheme Information Document(SID)",
    "Fund house",
    "Holdings",
    "Return calculator",
    "Tax implication",
    "List of HDFC Mutual Fund in India",
}

# Sections that carry no answer to the seven supported fact types.
DROP_SECTIONS = {
    "Understand terms",
    "Returns and rankings",
    "Compare similar funds",
    "Fund management",
    "Holdings",
    "Return calculator",
    "List of HDFC Mutual Fund in India",
}

JUNK_LINES = {
    "See All", "See more", "Compare", "View details",
    "Check past data", "Rate this fund", "Download the App", "Contact Us", "GROWW",
}

FOOTER_RE = re.compile(
    r"^(?:NSE BSE MCX|Download the App|Contact Us|GROWW$|\u00a9|c 2016|Version:|Mutual Fund investments are subject)",
    re.I,
)

FACT_TYPE_BY_LABEL = {
    "expense ratio": ("expense_ratio", "Expense ratio"),
    "min. for sip": ("min_sip", "Minimum SIP"),
    "min. for 1st investment": ("min_lumpsum", "Minimum first investment"),
    "min. for 2nd investment": ("min_additional", "Minimum additional investment"),
    "fund size (aum)": ("aum", "Fund size (AUM)"),
}

FACT_SECTION = {
    "expense_ratio": "Fund details",
    "min_sip": "Minimum investments",
    "min_lumpsum": "Minimum investments",
    "min_additional": "Minimum investments",
    "exit_load": "Exit load",
    "benchmark": "Fund benchmark",
    "riskometer": "Riskometer",
    "lock_in": "Lock-in",
    "aum": "Fund details",
    "amc_aum": "AMC overview",
    "amc_schemes": "AMC overview",
    "amc_age": "AMC overview",
}


# ------------------------------------------------------------------ fetching
def _manifest_path() -> Path:
    return config.RAW_DIR / "manifest.json"


def read_manifest() -> dict:
    path = _manifest_path()
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def write_manifest(manifest: dict) -> None:
    _manifest_path().write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def fetch_page(url: str, dest: Path) -> tuple[bool, str]:
    """Download one URL as UTF-8 bytes. Returns (ok, message)."""
    import requests

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
        ),
        "Accept-Language": "en-IN,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=45)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
        return True, f"HTTP {resp.status_code}, {len(resp.content):,} bytes"
    except Exception as exc:  # noqa: BLE001 - surfaced to the caller
        return False, f"{type(exc).__name__}: {exc}"


def ensure_snapshots(refresh: bool = False) -> dict:
    """Make sure every allow-listed page has a local HTML snapshot."""
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    manifest = read_manifest()
    for doc in config.ALL_DOCS:
        dest = config.RAW_DIR / f"{doc['id']}.html"
        entry = manifest.get(doc["url"], {})
        needs_fetch = refresh or not dest.exists()
        if needs_fetch:
            ok, message = fetch_page(doc["url"], dest)
            if ok:
                entry = {
                    "fetched_at": datetime.now(timezone.utc).astimezone().date().isoformat(),
                    "bytes": dest.stat().st_size,
                    "message": message,
                    "path": dest.name,
                }
                manifest[doc["url"]] = entry
                print(f"  fetched  {doc['id']:<16} {message}")
            elif dest.exists():
                print(f"  cached   {doc['id']:<16} fetch failed ({message}); using snapshot")
            else:
                raise SystemExit(f"Could not fetch {doc['url']} and no snapshot exists: {message}")
        else:
            print(f"  cached   {doc['id']:<16} {entry.get('fetched_at', 'unknown date')}")
    write_manifest(manifest)
    return manifest


# ------------------------------------------------------------------ parsing
def _is_inline_only(el) -> bool:
    for child in el.find_all(True, recursive=False):
        if child.name not in INLINE_TAGS:
            return False
    return True


def _make_soup(html: str) -> BeautifulSoup:
    """Parse with lxml when available, else the stdlib parser.

    lxml is only a speed-up: its native DLL is blocked by application-control
    policy on some managed Windows machines, so the loader must not depend on it.
    """
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001 - FeatureNotFound or a blocked DLL
        return BeautifulSoup(html, "html.parser")


def extract_lines(html: str) -> list[str]:
    """Flatten the page into an ordered list of readable text blocks."""
    soup = _make_soup(html)
    for tag in NOISE_TAGS:
        for el in soup.find_all(tag):
            el.decompose()

    root = soup.find("main") or soup.body or soup
    lines: list[str] = []
    for el in root.find_all(True):
        if not _is_inline_only(el):
            continue
        text = clean_text(el.get_text(" ", strip=True))
        if not text:
            continue
        parent = el.parent
        if parent is not None and _is_inline_only(parent):
            continue  # the top-most inline run already captured this text
        lines.append(text)

    # De-duplicate consecutive repeats produced by nested wrappers.
    deduped: list[str] = []
    for line in lines:
        if not deduped or deduped[-1] != line:
            deduped.append(line)
    return deduped


def trim_to_content(lines: list[str], doc_name: str) -> list[str]:
    """Slice from the page's H1 to the footer so nav and footer never reach the index."""
    # The page name also appears in sidebars, so pick the occurrence followed by
    # real content anchors (stat cards or a category line).
    anchors = {"aum", "min. for sip", "expense ratio", "fund size (aum)", "equity", "debt", "hybrid"}
    candidates = [i for i, line in enumerate(lines) if line.casefold() == doc_name.casefold()]
    start = 0
    for i in candidates:
        window = {l.strip().rstrip(":").lower() for l in lines[i + 1 : i + 12]}
        if window & anchors:
            start = i
            break
    else:
        if candidates:
            start = candidates[0]
        else:
            for i, line in enumerate(lines):
                if doc_name.casefold() in line.casefold():
                    start = i
                    break

    end = len(lines)
    for i in range(start + 1, len(lines)):
        if FOOTER_RE.match(lines[i]):
            end = i
            break
    return [l for l in lines[start:end] if l not in JUNK_LINES and len(l) > 1]


def segment(lines: list[str]) -> list[dict]:
    """Split lines into heading-scoped sections, dropping irrelevant ones."""
    sections: list[dict] = []
    current = {"heading": "Fund details", "lines": []}
    for line in lines:
        if line in HEADINGS:
            if current["lines"]:
                sections.append(current)
            current = {"heading": line, "lines": []}
        else:
            current["lines"].append(line)
    if current["lines"]:
        sections.append(current)
    return [s for s in sections if s["heading"] not in DROP_SECTIONS and s["lines"]]


def extract_facts(doc: dict, lines: list[str]) -> list[dict]:
    """Pull atomic label -> value facts out of the flattened page."""
    facts: dict[str, dict] = {}

    def add(fact_type: str, value: str, label: str | None = None, source: str = "page") -> None:
        value = clean_text(value).strip(" .;")
        if not value or fact_type in facts:
            return
        facts[fact_type] = {
            "fact_type": fact_type,
            "label": label or fact_type.replace("_", " ").title(),
            "value": value,
            "section": FACT_SECTION.get(fact_type, "Fund details"),
            "source": source,
        }

    # The AMC page's fund table has an "Expense ratio" column header and per-row
    # exit-load text that must never be mistaken for AMC-level facts.
    if doc["category"] == "amc":
        amc_labels = {"aum": "AUM", "no of schemes": "No. of Schemes", "amc age": "AMC Age"}
        for i, line in enumerate(lines[:-1]):
            key = line.strip().rstrip(":").lower()
            if key in amc_labels and looks_like_value(lines[i + 1]):
                fact_type = {"aum": "amc_aum", "no of schemes": "amc_schemes", "amc age": "amc_age"}[key]
                add(fact_type, lines[i + 1], amc_labels[key])
        return list(facts.values())

    # 1. Stat cards: a known label immediately followed by its value.
    for i, line in enumerate(lines[:-1]):
        key = line.strip().rstrip(":").lower()
        if key in FACT_TYPE_BY_LABEL and looks_like_value(lines[i + 1]):
            fact_type, label = FACT_TYPE_BY_LABEL[key]
            add(fact_type, lines[i + 1], label)

    # 1b. Exit load explicitly stated as Nil (the ELSS page does this).
    for i, line in enumerate(lines[:-1]):
        if line.strip().rstrip(":").lower() == "exit load":
            if lines[i + 1].strip().lower() in {"nil", "na", "n/a", "none", "-", "--"}:
                add("exit_load", "Nil", "Exit load")

    for line in lines:
        # 2. Benchmark is a single "Fund benchmark <index>" line.
        m = re.match(r"^fund benchmark\s+(.+)$", line, re.I)
        if m:
            add("benchmark", m.group(1), "Benchmark")

        # 3. Exit load statements, including the ELSS page's "Exit load / Nil".
        m = re.match(r"^exit load\s+(of|for)\s+(.+)$", line, re.I)
        if m:
            add("exit_load", f"{m.group(1)} {m.group(2)}", "Exit load")

        # 4. Riskometer: the standalone risk pill or the "is rated ... risk" sentence.
        m = re.match(r"^(very high|high|moderate|low)\s+risk$", line, re.I)
        if m:
            add("riskometer", f"{m.group(1).title()} risk", "Riskometer")
        m = re.search(r"is rated\s+(very high|high|moderate|low)\s+risk", line, re.I)
        if m:
            add("riskometer", f"{m.group(1).title()} risk", "Riskometer")

        # 5. ELSS lock-in ("ELSS • 3Y Lock-in").
        m = re.search(r"(\d+)\s*(?:y|yr|year|years)\s*lock[\s-]?in", line, re.I)
        if m:
            add("lock_in", f"{m.group(1)}-year lock-in", "Lock-in period")

        # 6. The consolidated summary sentence, which is the most reliable source.
        m = re.search(r"minimum sip investment is set to\s+(\u20b9?[\d,]+)", line, re.I)
        if m:
            add("min_sip", m.group(1), "Minimum SIP", source="summary")
        m = re.search(r"minimum lumpsum investment is\s+(\u20b9?[\d,]+)", line, re.I)
        if m:
            add("min_lumpsum", m.group(1), "Minimum first investment", source="summary")

    return list(facts.values())


def parse_document(doc: dict, html: str, fetched_at: str) -> dict:
    all_lines = extract_lines(html)
    lines = trim_to_content(all_lines, doc["name"])

    # The AMC page ends in a 84-row fund table that belongs to other schemes;
    # keep the AMC description above it and nothing below.
    if doc["category"] == "amc":
        for i, line in enumerate(lines):
            if line.startswith("List of HDFC Mutual Fund"):
                lines = lines[:i]
                break

    sections = segment(lines)
    facts = extract_facts(doc, lines)

    return {
        "doc_id": doc["id"],
        "doc_type": "amc" if doc["category"] == "amc" else "scheme",
        "scheme_id": doc["id"],
        "scheme_name": doc["name"],
        "short_name": doc["short"],
        "category": doc["category"],
        "amc": "HDFC Mutual Fund",
        "url": doc["url"],
        "title": doc["name"],
        "fetched_at": fetched_at,
        "sections": sections,
        "facts": facts,
        "line_count": len(lines),
    }


# ------------------------------------------------------------------ build
def build(refresh: bool = False) -> list[dict]:
    manifest = ensure_snapshots(refresh=refresh)
    config.PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    documents: list[dict] = []
    for doc in config.ALL_DOCS:
        path = config.RAW_DIR / f"{doc['id']}.html"
        html = path.read_text(encoding="utf-8", errors="replace")
        fetched_at = manifest.get(doc["url"], {}).get("fetched_at") or date.today().isoformat()
        parsed = parse_document(doc, html, fetched_at)
        documents.append(parsed)
        print(
            f"  parsed   {doc['id']:<16} sections={len(parsed['sections']):<3} "
            f"facts={len(parsed['facts']):<3} lines={parsed['line_count']}"
        )

    with config.DOCS_PATH.open("w", encoding="utf-8") as fh:
        for d in documents:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")

    print(f"\n  wrote {len(documents)} documents -> {config.DOCS_PATH.relative_to(config.ROOT)}")
    return documents


def verify() -> None:
    if not config.DOCS_PATH.exists():
        raise SystemExit("documents.jsonl missing — run the loading stage first.")
    docs = [json.loads(line) for line in config.DOCS_PATH.read_text(encoding="utf-8").splitlines() if line]
    print(f"STAGE 1 · LOADING — {len(docs)} documents\n")
    for d in docs:
        print(f"{d['scheme_name']}  [{d['category']}]  {d['fetched_at']}")
        print(f"  url      {d['url']}")
        print(f"  sections {len(d['sections'])}: {', '.join(s['heading'] for s in d['sections'])}")
        for f in d["facts"]:
            print(f"    - {f['label']:<28} {f['value']}")
        print()
    urls = {d["url"] for d in docs}
    assert urls <= config.ALLOWED_URLS, f"non-allow-listed URL in corpus: {urls - config.ALLOWED_URLS}"
    print("OK: every document URL is on the five-URL allow-list.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 1 — load the five allow-listed pages")
    parser.add_argument("--refresh", action="store_true", help="re-fetch pages instead of using snapshots")
    parser.add_argument("--verify", action="store_true", help="print the parsed corpus")
    args = parser.parse_args(argv)

    if args.verify:
        verify()
        return 0
    build(refresh=args.refresh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
