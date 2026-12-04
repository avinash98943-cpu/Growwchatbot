"""Pipeline stages: Loading -> Chunking -> Embedding -> Retrieval -> Generation.

Each stage is importable on its own (`python -m pipeline.stageN_*`) and reads the
previous stage's artifact from disk, never its memory.
"""
