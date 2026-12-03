"""Search from the command line: semantic, keyword, or both side by side.

Usage:
    python scripts/search.py "animals that make their own light"
    python scripts/search.py "Apollo 13" --mode keyword
    python scripts/search.py "jazz trumpet new orleans" --mode both -k 5

Needs lessons 05 (search_keyword) and 07 (search_semantic) to have been run.
"""
import argparse
import time

import psycopg
from pgvector.psycopg import register_vector

from settings import DATABASE_URL, load_model


def semantic(conn, model, query: str, k: int):
    # Step 1 (Python): text -> query vector, with the SAME model the articles were embedded with.
    # normalize_embeddings=True: unit length, like the stored vectors.
    started = time.perf_counter()
    q_vec = model.encode(query, normalize_embeddings=True)
    embed_ms = (time.perf_counter() - started) * 1000

    # Step 2 (Postgres): nearest stored vectors via the HNSW index.
    # register_vector (in main) lets us pass the numpy array straight in as a `vector`.
    started = time.perf_counter()
    rows = conn.execute(
        "SELECT title, similarity, snippet FROM search_semantic(%s, %s)", (q_vec, k)
    ).fetchall()
    db_ms = (time.perf_counter() - started) * 1000
    return rows, f"embed query {embed_ms:.0f} ms + database {db_ms:.0f} ms"


def keyword(conn, query: str, k: int):
    started = time.perf_counter()
    rows = conn.execute(
        "SELECT title, score, snippet FROM search_keyword(%s, %s)", (query, k)
    ).fetchall()
    return rows, f"database {(time.perf_counter() - started) * 1000:.0f} ms"


def show(label: str, rows, timing: str, score_name: str):
    print(f"\n== {label}  ({timing}) ==")
    if not rows:
        print("  (no results)")
    for i, (title, score, snippet) in enumerate(rows, 1):
        print(f"{i:>2}. {title}   [{score_name} {score:.3f}]")
        print(f"    {' '.join(snippet.split())[:160]}")  # collapse newlines, keep it short


def main():
    parser = argparse.ArgumentParser(description="Search the Wikipedia articles.")
    parser.add_argument("query")
    parser.add_argument("--mode", choices=["semantic", "keyword", "both"], default="both")
    parser.add_argument("-k", type=int, default=10, help="number of results")
    args = parser.parse_args()

    with psycopg.connect(DATABASE_URL) as conn:
        register_vector(conn)

        if args.mode in ("keyword", "both"):
            rows, timing = keyword(conn, args.query, args.k)
            # Keyword scores are negative BM25 (lower = better); semantic is similarity (higher = better).
            show("Keyword (BM25)", rows, timing, "score")

        if args.mode in ("semantic", "both"):
            # Loading the model takes a few seconds: that's a one-off cost per run of this script.
            # The FastAPI app will load it once at startup, so each search only pays the
            # "embed query" time (a few milliseconds).
            model = load_model()
            rows, timing = semantic(conn, model, args.query, args.k)
            show("Semantic (vectors)", rows, timing, "similarity")


if __name__ == "__main__":
    main()
