"""The search API.

Run (from the project root, with the venv active):
    uvicorn app:app --reload

Then open http://127.0.0.1:8000 for the search page,
or http://127.0.0.1:8000/docs for interactive API docs.

All the search logic lives in Postgres (search_keyword / search_semantic / search_hybrid,
lessons 05, 07, 08). This file only does what Postgres can't:
  - turn the query text into a vector (the embedding model runs in Python),
  - optionally rerank the top results with a cross-encoder (also a Python model),
  - validate input, and shape the results into JSON.
"""
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import psycopg
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import ConnectionPool

# Shared with the scripts, so the API embeds queries with exactly the same model as the articles.
from scripts.settings import DATABASE_URL, MODEL_NAME, RERANK_MODEL_NAME, load_model, load_reranker


# --------------------------------------------------------------------------------------
# Startup and shutdown
#
# "lifespan" runs once when the server starts (before the `yield`) and once when it stops
# (after). Anything slow goes here, so requests don't pay for it:
#   - the embedding model: a few seconds to load, then ~10 ms per query
#   - the reranker (cross-encoder): same idea, ~25 ms per article it reranks
#   - a pool of database connections: opening a connection is slow-ish, so we keep a few
#     open and lend one to each request
# All three are stored on app.state so every endpoint can reach them.
# --------------------------------------------------------------------------------------
def configure_connection(conn: psycopg.Connection):
    # Runs once for each new connection in the pool: teach it to send numpy arrays as `vector`.
    register_vector(conn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(f"Loading {MODEL_NAME}...")
    app.state.model = load_model()
    app.state.model.encode("warm up")  # the first encode is slow; do it now, not on the first request

    print(f"Loading {RERANK_MODEL_NAME}...")
    app.state.reranker = load_reranker()
    # Warm up with a realistic batch (long passages, many at once): a single tiny pair
    # isn't enough, and the first real reranked search would still take a few seconds.
    app.state.reranker.predict([("warm up", "warm up " * 300)] * 32, batch_size=32)

    app.state.pool = ConnectionPool(
        DATABASE_URL,
        min_size=1,          # keep at least one connection ready
        max_size=4,          # at most 4 searches talk to Postgres at the same time
        configure=configure_connection,
        kwargs={"row_factory": dict_row},  # rows come back as dicts: {"title": ..., "url": ...}
        open=False,
    )
    app.state.pool.open(wait=True)  # fail at startup (not on the first search) if Postgres is down
    print("Ready.")
    yield
    app.state.pool.close()


app = FastAPI(title="Wiki Search", lifespan=lifespan)


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------
def embed(query: str):
    """Text -> query vector (same model and settings as scripts/embed.py)."""
    return app.state.model.encode(query, normalize_embeddings=True)


# How much of each article the reranker reads: the same opening text we embedded
# (~300-400 tokens, inside the cross-encoder's 512-token limit for query + passage).
PASSAGE_CHARS = 1500


def fetch_passages(conn, rows: list[dict]) -> dict[int, str]:
    """{id: title + opening text} for each result: what the reranker will read.

    Search results only carry a short snippet, which isn't enough for the reranker.
    """
    # tuple_row: plain (id, passage) tuples here, so dict() turns them into {id: passage}.
    with conn.cursor(row_factory=tuple_row) as cur:
        return dict(cur.execute(
            "SELECT id, title || E'\\n' || left(body, %s) FROM articles WHERE id = ANY(%s)",
            (PASSAGE_CHARS, [row["id"] for row in rows]),
        ).fetchall())


def rerank_rows(query: str, rows: list[dict], passages: dict[int, str]) -> float:
    """Re-order `rows` in place by cross-encoder score. Returns the time it took in ms.

    Search found the candidates; now the cross-encoder reads (query, article) TOGETHER
    for each one and scores how well the article answers the query. Each row keeps its
    original position as original_rank, so you can see how far it moved.
    """
    started = time.perf_counter()

    # One (query, passage) pair per candidate -> one relevance score each (higher = better).
    pairs = [(query, passages[row["id"]]) for row in rows]
    scores = app.state.reranker.predict(pairs, batch_size=32)

    for position, (row, score) in enumerate(zip(rows, scores), 1):
        row["original_rank"] = position
        row["rerank_score"] = float(score)  # numpy float -> plain float, so it becomes JSON
    rows.sort(key=lambda row: row["rerank_score"], reverse=True)

    return (time.perf_counter() - started) * 1000


MARKER = re.compile(r"\[\[(.*?)\]\]")


def snippet_parts(snippet: str) -> list[dict]:
    """Split "a [[match]] b" into [{"text": "a ", "match": False}, {"text": "match", "match": True}, ...].

    search_keyword marks matched words with [[ ]] instead of HTML tags (lesson 05). Splitting
    them out here means the web page never has to treat article text as HTML: it can insert
    every part as plain text and only style the parts where match is True. Article text is
    untrusted, so this keeps anything hidden in it from running in the browser.
    """
    parts, last = [], 0
    for m in MARKER.finditer(snippet):
        if m.start() > last:
            parts.append({"text": snippet[last:m.start()], "match": False})
        parts.append({"text": m.group(1), "match": True})
        last = m.end()
    if last < len(snippet):
        parts.append({"text": snippet[last:], "match": False})
    return parts


# One SQL query per mode. Each returns the same columns, so the endpoint can treat them alike.
# NULL::bigint fills the rank columns a mode doesn't have.
SQL = {
    "keyword": """
        SELECT id, title, url, score, NULL::bigint AS keyword_rank, NULL::bigint AS semantic_rank, snippet
        FROM search_keyword(%(q)s, %(k)s)""",
    "semantic": """
        SELECT id, title, url, similarity AS score, NULL::bigint AS keyword_rank,
               NULL::bigint AS semantic_rank, snippet
        FROM search_semantic(%(qv)s, %(k)s)""",
    "hybrid": """
        SELECT id, title, url, rrf AS score, keyword_rank, semantic_rank, snippet
        FROM search_hybrid(%(q)s, %(qv)s, %(k)s,
                           kw_weight => %(kw_weight)s, sem_weight => %(sem_weight)s)""",
}


# --------------------------------------------------------------------------------------
# Endpoints
#
# They are plain `def` (not `async def`) on purpose: embedding and database calls block.
# FastAPI runs plain `def` endpoints in a thread pool, so one slow search doesn't freeze
# the whole server while it waits.
# --------------------------------------------------------------------------------------
INDEX_HTML = Path(__file__).resolve().parent / "static" / "index.html"


@app.get("/", include_in_schema=False)
def index():
    """The web page: a single HTML file that calls /search from the browser."""
    return FileResponse(INDEX_HTML)


@app.get("/health")
def health():
    """Is the database reachable, and how much data is loaded?"""
    with app.state.pool.connection() as conn:
        row = conn.execute("""
            SELECT count(*)         AS articles,
                   count(embedding) AS embedded_articles,
                   (SELECT extversion FROM pg_extension WHERE extname = 'pg_textsearch') AS pg_textsearch,
                   (SELECT extversion FROM pg_extension WHERE extname = 'vector')        AS pgvector
            FROM articles
        """).fetchone()
    return {"status": "ok", "model": MODEL_NAME, "reranker": RERANK_MODEL_NAME, **row}


@app.get("/search")
def search(
    # Query(...) declares validation rules. FastAPI checks them before our code runs and
    # answers 422 with a clear message if they fail.
    q: str = Query(min_length=1, max_length=300, description="What to search for"),
    mode: Literal["hybrid", "keyword", "semantic"] = "hybrid",
    k: int = Query(default=10, ge=1, le=50, description="Number of results"),
    kw_weight: float = Query(default=1.0, ge=0, le=5, description="Hybrid only: weight of keyword results"),
    sem_weight: float = Query(default=1.0, ge=0, le=5, description="Hybrid only: weight of semantic results"),
    rerank: bool = Query(default=False, description="Re-order the top results with a cross-encoder (slower, more precise)"),
    rerank_depth: int = Query(default=30, ge=1, le=50, description="How many search results the reranker reads"),
):
    q = q.strip()
    if not q:
        raise HTTPException(status_code=422, detail="Type a search query.")

    started = time.perf_counter()

    # Without reranking, ask the database for exactly k results.
    # With reranking, ask for MORE (rerank_depth), let the cross-encoder re-order them, keep the top k.
    # That's the point: an article at search position 25 can only reach the top 10 if the
    # reranker gets to read it. (Hybrid returns at most 40: 20 candidates from each method.)
    fetch = max(k, rerank_depth) if rerank else k
    params = {"q": q, "k": fetch, "kw_weight": kw_weight, "sem_weight": sem_weight, "qv": None}

    # Only embed when the mode needs a vector: keyword search doesn't.
    embed_ms = 0.0
    if mode in ("semantic", "hybrid"):
        params["qv"] = embed(q)
        embed_ms = (time.perf_counter() - started) * 1000

    try:
        with app.state.pool.connection() as conn:
            rows = conn.execute(SQL[mode], params).fetchall()
            passages = fetch_passages(conn, rows) if rerank and rows else {}
    except psycopg.errors.UndefinedFunction:
        # The SQL function for this mode hasn't been created (its lesson wasn't run).
        raise HTTPException(status_code=503, detail=f"Search mode '{mode}' isn't set up in the database yet.")

    # Rerank AFTER the `with` block: the connection is back in the pool by now, so other
    # searches can use it during the ~1 second the cross-encoder needs.
    rerank_ms = rerank_rows(q, rows, passages) if passages else 0.0

    rows = rows[:k]
    for row in rows:
        row["snippet"] = snippet_parts(row["snippet"] or "")

    return {
        "query": q,
        "mode": mode,
        "reranked": rerank,
        "timing_ms": {
            "embed": round(embed_ms, 1),
            "rerank": round(rerank_ms, 1),
            "total": round((time.perf_counter() - started) * 1000, 1),
        },
        "results": rows,
    }
