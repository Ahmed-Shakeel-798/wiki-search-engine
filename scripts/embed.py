"""Semantic search step 2: embed the longest articles and store the vectors in Postgres.

Usage:
    python scripts/embed.py --limit 500     # quick test (a minute or two)
    python scripts/embed.py                 # the full 25,000

Safe to stop (Ctrl+C) and re-run: every batch is saved as it finishes,
and a re-run only embeds articles that don't have a vector yet.
"""
import argparse
import os
import time
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from pgvector.psycopg import register_vector  # teaches psycopg to send numpy arrays as `vector`
from sentence_transformers import SentenceTransformer

# Same model and revision as scripts/embed_demo.py. Queries MUST later be embedded with
# exactly this model too, or their vectors won't be comparable with the stored ones.
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"

# How much of each article we embed (see the "why only the start" discussion):
# the model reads at most 256 tokens, and ~1,500 characters is about that much.
BODY_CHARS = 1500

# Two articles we always embed, even if they aren't among the longest,
# because we use them as test cases ("animals that make their own light" -> Bioluminescence).
ALWAYS_INCLUDE = ("Bioluminescence", "Volcano")

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/wiki")


def document_text(title: str, body_start: str) -> str:
    """The exact text we turn into a vector: the title, a newline, then the start of the body.

    Putting the title first means the vector always "knows" what the article is called.
    """
    return f"{title}\n{body_start}"


def select_ids_to_embed(conn, limit: int) -> list[int]:
    """Pick which articles get a vector, and return the ones that don't have one yet.

    Two steps, in this order on purpose:
      1. Choose the cohort: the `limit` longest articles (+ ALWAYS_INCLUDE).
         This list is the same on every run, because it only depends on word_count.
      2. From that cohort, keep only the articles whose embedding is still NULL.

    If we did it the other way round ("the 25k longest articles WITHOUT a vector"),
    every re-run would pick 25k NEW articles and slowly embed the whole table.
    """
    rows = conn.execute(
        """
        WITH cohort AS (
            (SELECT id FROM articles ORDER BY word_count DESC, id LIMIT %(limit)s)
            UNION
            (SELECT id FROM articles WHERE title = ANY(%(always)s))
        )
        SELECT a.id
        FROM articles a JOIN cohort c ON c.id = a.id
        WHERE a.embedding IS NULL
        ORDER BY a.id
        """,
        {"limit": limit, "always": list(ALWAYS_INCLUDE)},
    ).fetchall()
    return [r[0] for r in rows]


def main():
    parser = argparse.ArgumentParser(description="Embed the longest articles into articles.embedding.")
    parser.add_argument("--limit", type=int, default=25000, help="how many of the longest articles to embed")
    parser.add_argument("--batch-size", type=int, default=64, help="articles embedded (and saved) per batch")
    args = parser.parse_args()
    if args.limit < 1 or args.batch_size < 1:
        parser.error("--limit and --batch-size must be positive")

    # autocommit=True: each UPDATE batch is saved immediately. If the script crashes or you
    # press Ctrl+C, everything finished so far stays saved and the next run picks up from there.
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        register_vector(conn)

        ids = select_ids_to_embed(conn, args.limit)
        print(f"{len(ids):,} articles still need a vector "
              f"(cohort: {args.limit:,} longest + {len(ALWAYS_INCLUDE)} test articles).")
        if not ids:
            print("Nothing to do.")
            return

        # Loading the model takes a few seconds (and downloads it on the very first run).
        print(f"Loading {MODEL_NAME}...")
        model = SentenceTransformer(MODEL_NAME, revision=MODEL_REVISION, device="cpu")

        started = time.perf_counter()
        for start in range(0, len(ids), args.batch_size):
            batch_ids = ids[start:start + args.batch_size]

            # 1. Fetch this batch's text. left(body, N) cuts the body inside Postgres,
            #    so we don't send whole 10,000-word articles over the connection for nothing.
            rows = conn.execute(
                "SELECT id, title, left(body, %s) FROM articles WHERE id = ANY(%s)",
                (BODY_CHARS, batch_ids),
            ).fetchall()

            # 2. Embed the whole batch in one call. Batching is much faster than one call per
            #    article, because the network processes many texts at once.
            texts = [document_text(title, body_start) for _, title, body_start in rows]
            vectors = model.encode(texts, batch_size=args.batch_size, normalize_embeddings=True)

            # 3. Save. "AND embedding IS NULL" means we never overwrite an existing vector,
            #    so running two copies of this script by accident can't do any damage.
            with conn.cursor() as cur:
                cur.executemany(
                    "UPDATE articles SET embedding = %s WHERE id = %s AND embedding IS NULL",
                    [(vec, row[0]) for row, vec in zip(rows, vectors)],
                )

            # 4. Progress and a rough estimate of the time left.
            done = start + len(batch_ids)
            elapsed = time.perf_counter() - started
            rate = done / elapsed
            eta_min = (len(ids) - done) / rate / 60
            print(f"  {done:,}/{len(ids):,}  |  {rate:.0f} articles/s  |  ~{eta_min:.1f} min left", flush=True)

        # Refresh the planner's statistics now that ~25k rows have a vector.
        conn.execute("ANALYZE articles")
        print(f"Done: {len(ids):,} articles embedded in {(time.perf_counter() - started) / 60:.1f} min.")


if __name__ == "__main__":
    main()
