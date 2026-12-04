"""Search from the command line: hybrid (default), keyword, semantic, or all three.

Usage:
    python scripts/search.py "animals that make their own light"          # hybrid
    python scripts/search.py "Apollo 13" --mode keyword
    python scripts/search.py "jazz trumpet new orleans" --mode all -k 5    # compare all three

Needs lessons 05 (search_keyword), 07 (search_semantic) and 08 (search_hybrid).
"""
import argparse
import time

import psycopg
from pgvector.psycopg import register_vector

from settings import DATABASE_URL, load_model


def embed_query(model, query: str):
    """Python's half of semantic search: text -> query vector.

    Same model as the articles; normalize_embeddings=True gives unit length, like the stored vectors.
    """
    started = time.perf_counter()
    q_vec = model.encode(query, normalize_embeddings=True)
    return q_vec, (time.perf_counter() - started) * 1000


def semantic(conn, q_vec, k: int):
    # Postgres's half: nearest stored vectors via the HNSW index.
    # register_vector (in main) lets us pass the numpy array straight in as a `vector`.
    started = time.perf_counter()
    rows = conn.execute(
        "SELECT title, similarity, snippet FROM search_semantic(%s, %s)", (q_vec, k)
    ).fetchall()
    return rows, (time.perf_counter() - started) * 1000


def hybrid(conn, query: str, q_vec, k: int):
    # Both halves at once: the text for keyword search AND the vector for semantic search.
    started = time.perf_counter()
    rows = conn.execute(
        "SELECT title, rrf, keyword_rank, semantic_rank, snippet FROM search_hybrid(%s, %s, %s)",
        (query, q_vec, k),
    ).fetchall()
    return rows, (time.perf_counter() - started) * 1000


def keyword(conn, query: str, k: int):
    started = time.perf_counter()
    rows = conn.execute(
        "SELECT title, score, snippet FROM search_keyword(%s, %s)", (query, k)
    ).fetchall()
    return rows, (time.perf_counter() - started) * 1000


def short(snippet: str) -> str:
    return " ".join(snippet.split())[:160]  # collapse newlines, keep it short


def show(label: str, rows, timing: str, score_name: str):
    print(f"\n== {label}  ({timing}) ==")
    if not rows:
        print("  (no results)")
    for i, (title, score, snippet) in enumerate(rows, 1):
        print(f"{i:>2}. {title}   [{score_name} {score:.3f}]")
        print(f"    {short(snippet)}")


def show_hybrid(rows, timing: str):
    print(f"\n== Hybrid (RRF)  ({timing}) ==")
    if not rows:
        print("  (no results)")
    for i, (title, rrf, kw_rank, sem_rank, snippet) in enumerate(rows, 1):
        # "-" = that method didn't find this article in its top candidates.
        kw = f"#{kw_rank}" if kw_rank else "-"
        sem = f"#{sem_rank}" if sem_rank else "-"
        print(f"{i:>2}. {title}   [rrf {rrf:.4f} | keyword {kw}, semantic {sem}]")
        print(f"    {short(snippet)}")


# Which lesson creates which SQL function, for a helpful message if one is missing.
FUNCTION_LESSONS = {
    "search_keyword": "db/05_keyword_search.sql",
    "search_semantic": "db/07_semantic_search.sql",
    "search_hybrid": "db/08_hybrid_search.sql",
}


def main():
    try:
        run()
    except psycopg.errors.UndefinedFunction as error:
        # The SQL function doesn't exist in this database yet: its lesson hasn't been run.
        name = next((f for f in FUNCTION_LESSONS if f in str(error)), None)
        if name is None:
            raise
        lesson = FUNCTION_LESSONS[name]
        print(f"\nThe database has no {name}() function yet. Create it by running its lesson:")
        print(f"  docker exec wiki-search-db psql -U postgres -d wiki -f /{lesson}")
        raise SystemExit(1)


def run():
    parser = argparse.ArgumentParser(description="Search the Wikipedia articles.")
    parser.add_argument("query")
    parser.add_argument("--mode", choices=["hybrid", "keyword", "semantic", "all"], default="hybrid")
    parser.add_argument("-k", type=int, default=10, help="number of results")
    args = parser.parse_args()
    modes = ["keyword", "semantic", "hybrid"] if args.mode == "all" else [args.mode]

    with psycopg.connect(DATABASE_URL) as conn:
        register_vector(conn)

        if "keyword" in modes:
            rows, db_ms = keyword(conn, args.query, args.k)
            # Keyword scores are negative BM25 (lower = better); semantic is similarity (higher = better).
            show("Keyword (BM25)", rows, f"database {db_ms:.0f} ms", "score")

        if "semantic" in modes or "hybrid" in modes:
            # Loading the model takes a few seconds: a one-off cost per run of this script.
            # The FastAPI app will load it once at startup, so each search only pays the
            # "embed query" time.
            model = load_model()
            q_vec, embed_ms = embed_query(model, args.query)

            if "semantic" in modes:
                rows, db_ms = semantic(conn, q_vec, args.k)
                show("Semantic (vectors)", rows,
                     f"embed query {embed_ms:.0f} ms + database {db_ms:.0f} ms", "similarity")

            if "hybrid" in modes:
                rows, db_ms = hybrid(conn, args.query, q_vec, args.k)
                show_hybrid(rows, f"embed query {embed_ms:.0f} ms + database {db_ms:.0f} ms")


if __name__ == "__main__":
    main()
