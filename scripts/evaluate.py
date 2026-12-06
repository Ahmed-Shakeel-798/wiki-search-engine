"""Evaluate retrieval quality and latency on a hand-labelled query set.

Usage:
    python scripts/evaluate.py                  # summary tables (Markdown)
    python scripts/evaluate.py --details        # also the rank of the first relevant article per query

Methods compared (all return 10 results):
    keyword        search_keyword()   BM25 over title + body
    semantic       search_semantic()  HNSW over 384-dim embeddings (25k articles have vectors)
    hybrid         search_hybrid()    weighted RRF of the two lists above (defaults)
    hybrid+rerank  top 30 of hybrid, re-scored by a cross-encoder, top 10 kept

Metrics, over the queries in eval/queries.json:
    Hit@1, Hit@10  share of queries with a relevant article at rank 1 / in the top 10
    MRR@10         mean of 1/rank of the first relevant article (0 if none in the top 10)

Latency: each method runs every query twice; the second (warm) run is timed. It covers the
whole search as the API does it: query embedding, database time and reranking.
"""
import argparse
import json
import statistics
import time
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector

from settings import DATABASE_URL, ROOT, load_model, load_reranker

QUERIES_FILE = ROOT / "eval" / "queries.json"
K = 10
RERANK_DEPTH = 30
PASSAGE_CHARS = 1500  # same as app.py: title + opening text


class Searcher:
    def __init__(self, conn):
        self.conn = conn
        self.embedder = load_model()
        self.reranker = load_reranker()
        # Warm both models up so the first timed query isn't paying for it.
        self.embedder.encode("warm up")
        self.reranker.predict([("warm up", "warm up " * 300)] * 32, batch_size=32)

    def embed(self, q):
        return self.embedder.encode(q, normalize_embeddings=True)

    def titles(self, sql, params):
        return [row[0] for row in self.conn.execute(sql, params).fetchall()]

    def keyword(self, q):
        return self.titles("SELECT title FROM search_keyword(%s, %s)", (q, K))

    def semantic(self, q):
        return self.titles("SELECT title FROM search_semantic(%s, %s)", (self.embed(q), K))

    def hybrid(self, q):
        return self.titles("SELECT title FROM search_hybrid(%s, %s, %s)", (q, self.embed(q), K))

    def hybrid_rerank(self, q):
        rows = self.conn.execute(
            """
            SELECT h.title, a.title || E'\\n' || left(a.body, %s)
            FROM search_hybrid(%s, %s, %s) AS h JOIN articles a ON a.id = h.id
            ORDER BY h.rrf DESC
            """,
            (PASSAGE_CHARS, q, self.embed(q), RERANK_DEPTH),
        ).fetchall()
        if not rows:
            return []
        scores = self.reranker.predict([(q, passage) for _, passage in rows], batch_size=32)
        ranked = sorted(zip(scores, (title for title, _ in rows)), reverse=True)
        return [title for _, title in ranked[:K]]


def first_relevant_rank(results, relevant):
    """1-based rank of the first relevant title in results, or None."""
    for rank, title in enumerate(results, 1):
        if title in relevant:
            return rank
    return None


def summarise(ranks):
    n = len(ranks)
    return {
        "hit1": sum(1 for r in ranks if r == 1) / n,
        "hit10": sum(1 for r in ranks if r is not None) / n,
        "mrr": sum(1 / r for r in ranks if r is not None) / n,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--details", action="store_true", help="print per-query ranks")
    args = parser.parse_args()

    queries = json.loads(Path(QUERIES_FILE).read_text())["queries"]

    with psycopg.connect(DATABASE_URL) as conn:
        register_vector(conn)
        searcher = Searcher(conn)
        methods = {
            "keyword": searcher.keyword,
            "semantic": searcher.semantic,
            "hybrid": searcher.hybrid,
            "hybrid+rerank": searcher.hybrid_rerank,
        }

        # How many queries have at least one relevant article that semantic search can see?
        embedded = {
            row[0] for row in conn.execute(
                "SELECT title FROM articles WHERE embedding IS NOT NULL AND title = ANY(%s)",
                ([t for q in queries for t in q["relevant"]],),
            ).fetchall()
        }

        ranks = {m: [] for m in methods}
        latency = {m: [] for m in methods}
        for q in queries:
            for name, run in methods.items():
                run(q["query"])  # warm run (caches)
                started = time.perf_counter()
                results = run(q["query"])
                latency[name].append((time.perf_counter() - started) * 1000)
                ranks[name].append(first_relevant_rank(results, set(q["relevant"])))

    categories = sorted({q["category"] for q in queries})
    visible = sum(1 for q in queries if embedded & set(q["relevant"]))
    print(f"{len(queries)} queries; {visible} have a relevant article with an embedding "
          f"(visible to semantic search).\n")

    print("| Method | Hit@1 | Hit@10 | MRR@10 |")
    print("|---|---|---|---|")
    for m in methods:
        s = summarise(ranks[m])
        print(f"| {m} | {s['hit1']:.2f} | {s['hit10']:.2f} | {s['mrr']:.3f} |")

    print("\nMRR@10 by query type:\n")
    print("| Method | " + " | ".join(f"{c} (n={sum(q['category'] == c for q in queries)})" for c in categories) + " |")
    print("|---|" + "---|" * len(categories))
    for m in methods:
        cells = []
        for c in categories:
            subset = [r for r, q in zip(ranks[m], queries) if q["category"] == c]
            cells.append(f"{summarise(subset)['mrr']:.3f}")
        print(f"| {m} | " + " | ".join(cells) + " |")

    print("\nLatency per query (warm, ms):\n")
    print("| Method | median | p90 |")
    print("|---|---|---|")
    for m in methods:
        values = sorted(latency[m])
        p90 = values[min(len(values) - 1, round(0.9 * (len(values) - 1)))]
        print(f"| {m} | {statistics.median(values):.0f} | {p90:.0f} |")

    if args.details:
        print("\nRank of the first relevant article (- = not in top 10):\n")
        print("| Query | " + " | ".join(methods) + " |")
        print("|---|" + "---|" * len(methods))
        for i, q in enumerate(queries):
            cells = [str(ranks[m][i]) if ranks[m][i] else "-" for m in methods]
            print(f"| {q['query']} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
