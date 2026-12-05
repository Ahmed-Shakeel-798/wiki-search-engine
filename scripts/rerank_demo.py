"""Step 1 of reranking: see what a cross-encoder does, on real hybrid results.

Usage:
    python scripts/rerank_demo.py "animals that produce light"
    python scripts/rerank_demo.py "first person to land on the moon" -n 30

What happens:
  1. Hybrid search (keyword + semantic, lesson 08) returns the top N candidates.   (fast, rough)
  2. The cross-encoder reads (query, article text) for each candidate and scores it. (slow, precise)
  3. We sort by that score and print the old rank next to the new one.

Why not just use the cross-encoder for everything? It has no index: it must run the whole
network once PER ARTICLE for every query. 30 articles is fine; 241,787 is not.
So: retrieve cheaply, then rerank the short list carefully ("retrieve then rerank").
"""
import argparse
import time

import psycopg
from pgvector.psycopg import register_vector

from settings import DATABASE_URL, load_model, load_reranker

# How much of each article the cross-encoder reads. The model's limit is 512 tokens for
# query + passage together; ~1,500 characters is roughly 300-400 tokens, so it fits.
# Same opening text we embedded, so both models see the same part of the article.
PASSAGE_CHARS = 1500


def candidates(conn, query: str, q_vec, n: int):
    """Hybrid top-n, plus the opening text of each article for the reranker to read."""
    return conn.execute(
        """
        SELECT h.title, h.keyword_rank, h.semantic_rank,
               a.title || E'\n' || left(a.body, %s) AS passage
        FROM search_hybrid(%s, %s, %s) AS h
        JOIN articles a ON a.id = h.id
        ORDER BY h.rrf DESC
        """,
        (PASSAGE_CHARS, query, q_vec, n),
    ).fetchall()


def main():
    parser = argparse.ArgumentParser(description="Rerank hybrid results with a cross-encoder.")
    parser.add_argument("query")
    parser.add_argument("-n", type=int, default=30, help="how many hybrid results to rerank")
    parser.add_argument("--show", type=int, default=10, help="how many reranked results to print")
    args = parser.parse_args()

    print("Loading models...")
    embedder = load_model()
    reranker = load_reranker()

    with psycopg.connect(DATABASE_URL) as conn:
        register_vector(conn)
        q_vec = embedder.encode(args.query, normalize_embeddings=True)
        rows = candidates(conn, args.query, q_vec, args.n)

    if not rows:
        print("No results.")
        return

    # The cross-encoder takes PAIRS: the query is fed in together with every passage.
    # Inside, both go through the transformer as one input ("[CLS] query [SEP] passage [SEP]"),
    # so every query word can attend to every article word. That is what makes it precise.
    pairs = [(args.query, passage) for _, _, _, passage in rows]
    started = time.perf_counter()
    scores = reranker.predict(pairs, batch_size=32)  # one number per pair; higher = more relevant
    rerank_ms = (time.perf_counter() - started) * 1000

    # Attach each score to its row, remembering the hybrid position (1-based) for comparison.
    scored = [(score, hybrid_pos, row) for hybrid_pos, (score, row) in enumerate(zip(scores, rows), 1)]
    scored.sort(key=lambda item: item[0], reverse=True)

    print(f"\nReranked {len(rows)} hybrid results in {rerank_ms:.0f} ms\n")
    print(f"{'new':>4} {'old':>4}  {'move':>5}  {'score':>6}  title   [keyword / semantic rank]")
    for new_pos, (score, hybrid_pos, (title, kw, sem, _)) in enumerate(scored[: args.show], 1):
        move = hybrid_pos - new_pos
        arrow = f"+{move}" if move > 0 else (str(move) if move < 0 else "=")
        kw_s = f"#{kw}" if kw else "-"
        sem_s = f"#{sem}" if sem else "-"
        print(f"{new_pos:>4} {hybrid_pos:>4}  {arrow:>5}  {score:>6.2f}  {title}   [{kw_s} / {sem_s}]")


if __name__ == "__main__":
    main()
