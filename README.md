# Wiki Search Engine

A search engine for **241,787 Simple English Wikipedia articles**, built entirely inside **PostgreSQL**. It runs keyword search (BM25), semantic search (vector embeddings), and a hybrid of the two, behind a FastAPI backend and a small search page.

No Elasticsearch, no separate vector database: indexes, ranking, and fusion all live in one Postgres instance.

<p align="center">
  <img src="docs/hybrid-search.png" alt="Hybrid search for 'First person to land on moon': Apollo 11 ranks first" width="620">
</p>

## Why

Search usually means running two systems: a text engine like Elasticsearch for keywords, and a vector database for meaning, glued together in application code. This project tests whether **Postgres alone** can do both well, with:

- **Keyword search** that ranks like a real search engine (BM25), not just "all words must match"
- **Semantic search** that finds articles by meaning, even when they share no words with the query
- **Hybrid search** that fuses both result lists, with a dial to lean either way
- **Fast responses** on a laptop, using proper indexes rather than scanning every row

This is the same retrieval layer that RAG (retrieval-augmented generation) systems sit on top of.

## Keyword vs semantic vs hybrid

Each method fails differently, which is why the hybrid exists.

**Keyword search wins on exact names.** For "Apollo 13", BM25 puts the Apollo 13 article and the 1995 movie at the top, because the exact words appear in them.

**Semantic search wins on meaning, but can miss the exact thing you named.** The same query in semantic mode returns articles *about* the Apollo program (the Lunar Module, Saturn V, other missions), but not Apollo 13 itself.

| Keyword: "Apollo 13" | Semantic: "Apollo 13" |
|---|---|
| ![Keyword search for Apollo 13: Apollo 13 is the top result](docs/keyword-apollo-13.png) | ![Semantic search for Apollo 13: related Apollo articles, but not Apollo 13](docs/semantic-apollo-13.png) |

**Hybrid search combines the two.** For "First person to land on moon", Apollo 11 is only keyword result #15 but semantic result #1, so the fused ranking puts it first. Neil Armstrong doesn't make the keyword list at all, but semantic search ranks him #2. Sliding the weight toward semantic moves him from #4 up to #2:

| Balanced | Leaning semantic |
|---|---|
| ![Hybrid search, balanced weights: Neil Armstrong is fourth](docs/hybrid-search.png) | ![Hybrid search leaning semantic: Neil Armstrong moves to second](docs/hybrid-leaning-semantic.png) |

Each result shows where it ranked in each list (`keyword #15`, `semantic #1`), so you can see why the hybrid ordered things the way it did.

## Architecture

```
 browser / curl
       │  GET /search?q=...&mode=hybrid
       ▼
 ┌────────────────────────────┐
 │  FastAPI (app.py)          │  embeds the query with all-MiniLM-L6-v2 (local, CPU)
 └─────────────┬──────────────┘
               │  one SQL function call
               ▼
 ┌──────────────────────────────────────────────────────────┐
 │  PostgreSQL 17                                           │
 │                                                          │
 │  search_keyword()   BM25 indexes on title + body         │
 │                     (pg_textsearch)                      │
 │  search_semantic()  HNSW index on 384-dim embeddings     │──▶ ranked results
 │                     (pgvector)                           │    + highlighted snippets
 │  search_hybrid()    weighted Reciprocal Rank Fusion      │
 │                     of the two lists above               │
 └──────────────────────────────────────────────────────────┘
```

All ranking logic is in SQL functions, so the API stays thin. It validates the request, embeds the query when needed, calls one function, and formats the result.

## How ranking works

**Keyword (BM25):** takes the top 100 candidates from a body index and the top 100 from a title index, then re-ranks them by `body_score + 0.5 × title_score`. A matching title counts, but doesn't drown out a strong body match.

**Semantic:** article title + opening text is embedded with `all-MiniLM-L6-v2` (384 dimensions) and searched by cosine distance through an HNSW index (`m = 16`, `ef_construction = 64`). The 25,000 longest articles are embedded, which keeps the embedding step to minutes on a laptop CPU.

**Hybrid (Reciprocal Rank Fusion):** each article scores `kw_weight / (rrf_k + keyword_rank) + sem_weight / (rrf_k + semantic_rank)`. RRF only uses ranks, so it doesn't need BM25 scores and cosine distances on the same scale. The textbook settings (`rrf_k = 60`, 50 candidates per list) let articles that were mediocre in both lists beat a clear #1 in one list. After measuring on real queries, the defaults are `rrf_k = 10` with 20 candidates per list.

## Performance

Measured on a laptop, from the screenshots above:

| Mode | Response time |
|---|---|
| Semantic | ~27 ms (including ~20 ms to embed the query) |
| Keyword | ~145 ms |
| Hybrid | ~210–235 ms |

## Tech stack

- **Database:** PostgreSQL 17, [pg_textsearch](https://github.com/timescale/pg_textsearch) (BM25), [pgvector](https://github.com/pgvector/pgvector) (HNSW)
- **Backend:** Python, FastAPI, psycopg 3 (connection pool)
- **Embeddings:** sentence-transformers, `all-MiniLM-L6-v2`, running locally
- **Data:** [Simple English Wikipedia](https://huggingface.co/datasets/wikimedia/wikipedia) (2023-11-01 snapshot), via Hugging Face
- **Infra:** Docker Compose

## Running it locally

Requires Docker and Python 3.11+.

**1. Start PostgreSQL.** The image bundles PostgreSQL 17 with both extensions. The first start downloads about 4 GB.

```bash
docker compose up -d
```

**2. Create the schema.**

```bash
docker exec -i wiki-search-db psql -U postgres -d wiki < db/schema.sql
```

On Windows PowerShell: `Get-Content db/schema.sql | docker exec -i wiki-search-db psql -U postgres -d wiki`

**3. Set up Python.**

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**4. Load the articles and embed the longest ones.** Both scripts are safe to stop and re-run.

```bash
python scripts/load.py           # all 241,787 articles (add --limit 1000 for a quick test)
python scripts/embed.py          # 25,000 embeddings, roughly 10-20 minutes on a laptop CPU
```

**5. Build the indexes and search functions.**

```bash
docker exec wiki-search-db psql -U postgres -d wiki -f /db/05_keyword_search.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/06_vector_index.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/07_semantic_search.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/08_hybrid_search.sql
```

**6. Start the API.**

```bash
uvicorn app:app --reload
```

Open http://127.0.0.1:8000 for the search page.

## API

| Endpoint | What it does |
|---|---|
| `GET /search?q=apollo 13&mode=hybrid&k=10` | Search. `mode` is `hybrid` (default), `keyword` or `semantic`. Hybrid also takes `kw_weight` and `sem_weight` (0–5, default 1). |
| `GET /search?q=apollo 13&rerank=true` | Any mode, reranked: the top `rerank_depth` results (default 30) are re-scored by a cross-encoder (`ms-marco-MiniLM-L6-v2`) and the best `k` returned. Each result gets `rerank_score` and `original_rank`. Adds roughly 0.8 s on a CPU. |
| `GET /health` | Database status and article counts |
| `GET /docs` | Interactive API docs (generated by FastAPI) |

Snippets come back as a list of `{"text", "match"}` parts, so a client can highlight matches without treating article text as HTML.

There's also a command-line search:

```bash
python scripts/search.py "animals that make their own light" --mode all   # keyword, semantic and hybrid side by side
```

## Project structure

| Path | What's in it |
|---|---|
| `app.py` | FastAPI app: search API, health check, serves the search page |
| `static/index.html` | The search page |
| `db/schema.sql` | The `articles` table |
| `db/05`–`08_*.sql` | Indexes and the `search_keyword`, `search_semantic` and `search_hybrid` functions |
| `db/02`–`04b_*.sql` | Earlier experiments: plain full-text search vs BM25, and ways to weight titles |
| `scripts/load.py` | Downloads Wikipedia and loads it into Postgres |
| `scripts/embed.py` | Generates the article embeddings |
| `scripts/search.py` | Command-line search |
| `notes.md` | My study notes from building this |

## Credits

Article text comes from [Simple English Wikipedia](https://simple.wikipedia.org), available under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
