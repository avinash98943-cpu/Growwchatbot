"""Build the whole index: Loading -> Chunking -> Embedding.

    python scripts/build_index.py            # use cached snapshots
    python scripts/build_index.py --refresh  # re-fetch the five pages first
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline import stage1_loading, stage2_chunking, stage3_embedding  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the MF FAQ index end to end")
    parser.add_argument("--refresh", action="store_true", help="re-fetch the five source pages")
    args = parser.parse_args()

    print("\n=== STAGE 1 · LOADING ===")
    stage1_loading.build(refresh=args.refresh)

    print("\n=== STAGE 2 · CHUNKING ===")
    stage2_chunking.build()

    print("\n=== STAGE 3 · EMBEDDING ===")
    stage3_embedding.build()

    print("\nDone. Start the app with: uvicorn app.server:app --port 8000")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
