# Wiki Search Engine

A Wikipedia search engine built entirely within PostgreSQL, using BM25 keyword matching, vector embeddings, and reciprocal rank fusion, with results served through a FastAPI backend.

## Goals

- **Keyword search** across **241,787** Wikipedia articles using BM25 ranking
- **Semantic search** across **25,000** articles using vector embeddings
- **Hybrid ranking** that combines keyword and semantic results with Reciprocal Rank Fusion (RRF)
- Everything lives in **one PostgreSQL database**: no separate search engine or vector store
- Results served through a **FastAPI** backend

## Architecture

```
            ┌──────────────┐
  query ──▶ │   FastAPI    │
            └──────┬───────┘
                   │
        ┌──────────▼───────────┐
        │      PostgreSQL      │
        │                      │
        │  BM25 keyword index  │──┐
        │  Vector embeddings   │──┼──▶ Reciprocal Rank Fusion ──▶ ranked results
        └──────────────────────┘  │
```

## Getting started

### 1. Start PostgreSQL

Requires Docker. The database image bundles PostgreSQL 17, pg_textsearch 1.5.1 and pgvector 0.8.7.

```bash
docker compose up -d
```

The first start downloads a ~4 GB image and creates both extensions automatically (`db/init/01-extensions.sql`).

### 2. Check the extensions loaded

```bash
docker exec -it wiki-search-db psql -U postgres -d wiki -c "SELECT extname, extversion FROM pg_extension;"
```

You should see `pg_textsearch | 1.5.1` and `vector | 0.8.7`.

Connection string: `postgresql://postgres:postgres@localhost:5432/wiki`

### 3. Create the schema

macOS / Linux:

```bash
docker exec -i wiki-search-db psql -U postgres -d wiki < db/schema.sql
```

Windows PowerShell:

```powershell
Get-Content db/schema.sql | docker exec -i wiki-search-db psql -U postgres -d wiki
```

Creates the `articles` table. Safe to run more than once.

### 4. Set up Python

Requires Python 3.11 or newer.

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 5. Load the articles

Downloads the Simple English Wikipedia snapshot (20231101.simple) from Hugging Face and loads it into `articles`.

```bash
python scripts/load.py --limit 1000   # quick test
python scripts/load.py                # all 241,787 articles
```

Safe to re-run: articles already in the table are skipped.

### 6. Embed the longest articles

Embeds title + first 1,500 characters of the 25,000 longest articles (plus "Bioluminescence" and "Volcano")
with `all-MiniLM-L6-v2`, running locally on the CPU, and stores the vectors in `articles.embedding`.

```bash
python scripts/embed.py --limit 500   # quick test
python scripts/embed.py               # all 25,000 (roughly 10-20 minutes on a laptop CPU)
```

Safe to stop and re-run: it continues where it left off.

## Lessons

Each lesson is a SQL file in `db/` that prints its results with timings. Run them in order:

```bash
docker exec wiki-search-db psql -U postgres -d wiki -f /db/02_baseline.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/03_bm25.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/04_search_fields.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/04b_title_weight.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/05_keyword_search.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/06_vector_index.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/07_semantic_search.sql
docker exec wiki-search-db psql -U postgres -d wiki -f /db/08_hybrid_search.sql
```

| Lesson | File | What it shows |
|---|---|---|
| 02 | `db/02_baseline.sql` | Built-in full-text search: no index vs GIN index, and why "all words must match" hurts |
| 03 | `db/03_bm25.sql` | BM25 index with pg_textsearch: ranked top-k results, rare words weigh more |
| 04 | `db/04_search_fields.sql` | Making titles count: four ways to combine title and body, compared side by side |
| 04b | `db/04b_title_weight.sql` | Tuning how much the title counts, using body + title candidates |
| 05 | `db/05_keyword_search.sql` | Final keyword search: drops unused indexes, creates `search_keyword()` with highlighted snippets |
| 06 | `db/06_vector_index.sql` | HNSW vector index: exact vs approximate search, recall vs `ef_search` (needs `scripts/embed.py` first) |
| 07 | `db/07_semantic_search.sql` | Final semantic search: creates `search_semantic()` |
| 08 | `db/08_hybrid_search.sql` | Hybrid search: reciprocal rank fusion of keyword and semantic results, tuned on real queries |

## Keyword search

After lesson 05 the database has a `search_keyword()` function:

```sql
SELECT title, score, snippet FROM search_keyword('Apollo 13');           -- top 10
SELECT title FROM search_keyword('volcano', k => 5, title_weight => 0);   -- body-only ranking
```

Ranking: top 100 candidates from the body BM25 index plus top 100 from the title BM25 index,
re-ranked by `body_score + 0.5 * title_score` (lower is better). Snippets mark matched words with `[[ ]]`.

## Searching from the command line

After lessons 05, 07 and 08:

```bash
python scripts/search.py "animals that make their own light"            # hybrid (default)
python scripts/search.py "animals that make their own light" --mode all  # keyword, semantic and hybrid
python scripts/search.py "Apollo 13" --mode keyword -k 5
python scripts/search.py "jazz trumpet new orleans" --mode semantic
```

## Search API

After lessons 05, 07 and 08, start the API from the project root:

```bash
uvicorn app:app --reload
```

- Search page: http://127.0.0.1:8000
- Interactive docs: http://127.0.0.1:8000/docs
- `GET /health`: database status and article counts
- `GET /search?q=apollo 13&mode=hybrid&k=10`: `mode` is `hybrid` (default), `keyword` or `semantic`;
  hybrid also takes `kw_weight` and `sem_weight` (default 1)

Snippets come back as a list of `{"text", "match"}` parts, so a page can highlight matches without treating article text as HTML.

## Status

🚧 Work in progress.
