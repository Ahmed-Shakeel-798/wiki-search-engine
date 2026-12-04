"""The search API.

Run (from the project root, with the venv active):
    uvicorn app:app --reload

Then open http://127.0.0.1:8000 for the search page,
or http://127.0.0.1:8000/docs for interactive API docs.

All the search logic lives in Postgres (search_keyword / search_semantic / search_hybrid,
lessons 05, 07, 08). This file only does what Postgres can't:
  - turn the query text into a vector (the embedding model runs in Python),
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
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# Shared with the scripts, so the API embeds queries with exactly the same model as the articles.
from scripts.settings import DATABASE_URL, MODEL_NAME, load_model


# --------------------------------------------------------------------------------------
# Startup and shutdown
#
# "lifespan" runs once when the server starts (before the `yield`) and once when it stops
# (after). Anything slow goes here, so requests don't pay for it:
#   - the embedding model: a few seconds to load, then ~10 ms per query
#   - a pool of database connections: opening a connection is slow-ish, so we keep a few
#     open and lend one to each request
# Both are stored on app.state so every endpoint can reach them.
# --------------------------------------------------------------------------------------
def configure_connection(conn: psycopg.Connection):
    # Runs once for each new connection in the pool: teach it to send numpy arrays as `vector`.
    register_vector(conn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(f"Loading {MODEL_NAME}...")
    app.state.model = load_model()
    app.state.model.encode("warm up")  # the first encode is slow; do it now, not on the first request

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
    return {"status": "ok", "model": MODEL_NAME, **row}


@app.get("/search")
def search(
    # Query(...) declares validation rules. FastAPI checks them before our code runs and
    # answers 422 with a clear message if they fail.
    q: str = Query(min_length=1, max_length=300, description="What to search for"),
    mode: Literal["hybrid", "keyword", "semantic"] = "hybrid",
    k: int = Query(default=10, ge=1, le=50, description="Number of results"),
    kw_weight: float = Query(default=1.0, ge=0, le=5, description="Hybrid only: weight of keyword results"),
    sem_weight: float = Query(default=1.0, ge=0, le=5, description="Hybrid only: weight of semantic results"),
):
    q = q.strip()
    if not q:
        raise HTTPException(status_code=422, detail="Type a search query.")

    started = time.perf_counter()
    params = {"q": q, "k": k, "kw_weight": kw_weight, "sem_weight": sem_weight, "qv": None}

    # Only embed when the mode needs a vector: keyword search doesn't.
    embed_ms = 0.0
    if mode in ("semantic", "hybrid"):
        params["qv"] = embed(q)
        embed_ms = (time.perf_counter() - started) * 1000

    try:
        with app.state.pool.connection() as conn:
            rows = conn.execute(SQL[mode], params).fetchall()
    except psycopg.errors.UndefinedFunction:
        # The SQL function for this mode hasn't been created (its lesson wasn't run).
        raise HTTPException(status_code=503, detail=f"Search mode '{mode}' isn't set up in the database yet.")

    for row in rows:
        row["snippet"] = snippet_parts(row["snippet"] or "")

    return {
        "query": q,
        "mode": mode,
        "timing_ms": {"embed": round(embed_ms, 1), "total": round((time.perf_counter() - started) * 1000, 1)},
        "results": rows,
    }
