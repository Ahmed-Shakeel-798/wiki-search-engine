# Wiki Search Engine

[![CI](https://github.com/Ahmed-Shakeel-798/wiki-search-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/Ahmed-Shakeel-798/wiki-search-engine/actions/workflows/ci.yml)

**Lexical, dense and hybrid retrieval with cross-encoder reranking, built entirely inside PostgreSQL.**

A search engine over all **241,787 articles** of Simple English Wikipedia. BM25 keyword search, vector search, rank fusion and the data all live in a single Postgres 17 instance. There is no Elasticsearch and no separate vector database. A thin FastAPI service embeds queries, optionally reranks results with a cross-encoder, and serves a search UI.

<p align="center">
  <img src="docs/hybrid-reranked.png" alt="Hybrid search with reranking for 'first person to land on the moon': Neil Armstrong moves from position 7 to 1" width="640">
</p>

## Abstract

Production search usually pairs a lexical engine (for exact terms) with a vector store (for meaning) and merges their results in application code. This project tests whether a single PostgreSQL instance can host the whole retrieval stack, using two extensions:
- [pg_textsearch](https://github.com/timescale/pg_textsearch) for BM25 ranking,
- [pgvector](https://github.com/pgvector/pgvector) for HNSW approximate nearest-neighbour search.

Lexical and dense results are combined with weighted Reciprocal Rank Fusion (RRF) inside a SQL function. A cross-encoder can optionally rerank the fused list.

On a hand-labelled set of 32 queries:
- **Hybrid retrieval has the highest recall** (Hit@10 0.94).
- **Adding a cross-encoder reranker gives the best ranking quality** (MRR@10 0.588 → 0.740, Hit@1 0.44 → 0.62), at a cost of about 0.7 s per query on a CPU.
- **Every database-side search finishes in under 100 ms** (median), including query embedding.

## Quick start

Requires only Docker. One command builds the app, downloads the data, sets up the database and starts the search page:

```bash
git clone https://github.com/Ahmed-Shakeel-798/wiki-search-engine.git
cd wiki-search-engine
docker compose --profile app up
```

Then open **http://localhost:8000**.

The **first start** does the full pipeline: build the app image, download the pinned Wikipedia snapshot from Hugging Face, load 241,787 articles, embed the 25,000 longest, then build the indexes and search functions. It took 8.3 minutes after the image build on 4 CPU cores, and may take 10–20 minutes on a laptop; the setup log shows progress and time left. **Later starts take seconds**, because every step that's already done is skipped.

| Command | What it does |
|---|---|
| `docker compose --profile app up -d` | Run in the background |
| `docker compose --profile app down` | Stop. The data is kept |
| `docker compose --profile app down -v` | Stop **and delete the data**; the next start rebuilds it |
| `SETUP_LOAD_LIMIT=3000 SETUP_EMBED_COUNT=500 docker compose --profile app up` | Quick trial with a small subset (under a minute of setup). Use `down -v` before switching back to the full data |
| `APP_PORT=8080 docker compose --profile app up` | Serve on another port |

**Skip the image build** by using the ready-made image, which CI publishes after every passing build of `main`:

```bash
APP_IMAGE=ghcr.io/ahmed-shakeel-798/wiki-search-engine:latest docker compose --profile app up --no-build
```

Plain `docker compose up -d` (without `--profile app`) starts only the database, for working through the step-by-step setup below.

## Key results

| Method | Hit@1 | Hit@10 | MRR@10 | Median latency |
|---|---|---|---|---|
| Keyword (BM25) | 0.31 | 0.59 | 0.426 | 47 ms |
| Semantic (dense) | 0.53 | 0.88 | 0.657 | 9 ms |
| Hybrid (RRF) | 0.44 | **0.94** | 0.588 | 62 ms |
| Hybrid + cross-encoder rerank | **0.62** | 0.91 | **0.740** | 768 ms |

32 queries, 10 results per query. Latency is end to end per query (embedding + database + reranking), warm, measured on 4 vCPUs (Intel Xeon @ 2.3 GHz) with no GPU. Setup and caveats are in [Evaluation](#evaluation).

## System overview

```
                      GET /search?q=...&mode=hybrid&rerank=true
                                     │
                    ┌────────────────▼─────────────────┐
                    │  FastAPI  (app.py)               │
                    │  1. embed query  all-MiniLM-L6-v2│  ~15 ms, CPU
                    └────────────────┬─────────────────┘
                                     │ one SQL call: search_hybrid(q, q_vec, k)
 ┌───────────────────────────────────▼─────────────────────────────────────────────┐
 │  PostgreSQL 17                                                                  │
 │                                                                                 │
 │   search_keyword(q, 20)                   search_semantic(q_vec, 20)            │
 │   BM25: body index + title index          HNSW: cosine distance, 384 dims       │
 │   top 100 each → body + 0.5·title         ef_search = 100                       │
 │            │ ranks 1..20                           │ ranks 1..20                │
 │            └──────────────┐          ┌─────────────┘                            │
 │                     FULL JOIN on article id  (≤ 40 candidates)                  │
 │              rrf = w_kw / (10 + rank_kw)  +  w_sem / (10 + rank_sem)            │
 │                           ORDER BY rrf DESC LIMIT k                             │
 └───────────────────────────────────┬─────────────────────────────────────────────┘
                                     │ top k (k = 30 when reranking)
                    ┌────────────────▼─────────────────┐
                    │  2. rerank (optional)            │
                    │  cross-encoder reads each        │  ~25 ms per candidate, CPU
                    │  (query, title + opening text)   │
                    │  → sort by score, keep top 10    │
                    └────────────────┬─────────────────┘
                                     ▼
                       JSON: results, both ranks, scores,
                       highlighted snippets, per-stage timings
```

All three retrieval strategies are SQL functions, so any client (`psql`, the API, a script) gets the same ranking from one round trip. Python only runs the two neural models, because they can't run inside Postgres.

## Corpus

| | |
|---|---|
| Source | [`wikimedia/wikipedia`](https://huggingface.co/datasets/wikimedia/wikipedia), config `20231101.simple`, pinned to a dataset revision with a SHA-256 checksum |
| Articles | 241,787 (title, URL, body text, word count) |
| Embedded subset | The 25,000 longest articles (10.3% of the corpus). Embedding text: title + first 1,500 characters |
| Index sizes | BM25 body 108 MB · BM25 title 11 MB · HNSW 49 MB |

Embedding only part of the corpus keeps the embedding step to minutes on a laptop CPU. The consequences are measured and discussed below.

## Methods

### 1. Lexical retrieval: field-weighted BM25

Separate BM25 indexes cover the title and the body (`pg_textsearch`, English stemming). For a query, the top 100 candidates are taken from each index, unioned, and scored by

$$\text{score}(d) = \text{BM25}_\text{body}(d) + 0.5 \cdot \text{BM25}_\text{title}(d)$$

Taking candidates from both indexes matters: an article whose title matches exactly but whose body is short could otherwise miss the body index's top 100 entirely. The title weight of 0.5 came from comparing weights of 0, 0.5, 1 and 2 ([`db/04b_title_weight.sql`](db/04b_title_weight.sql)):
- higher weights help "find the article named X" queries,
- but they bury topical queries under pages whose titles merely contain a query word (e.g. *Utah Jazz* for "jazz trumpet new orleans").

Snippets come from `ts_headline`, with matched terms marked.

### 2. Dense retrieval: bi-encoder + HNSW

Articles and queries are embedded with [`sentence-transformers/all-MiniLM-L6-v2`](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) (384 dimensions, L2-normalised, pinned revision), and ranked by cosine distance through an HNSW index (`m = 16`, `ef_construction = 64`, `ef_search = 100`).

| Exact scan (25k vectors) | HNSW | Recall@10 at `ef_search` = 10 / 40 / 100 | Build time |
|---|---|---|---|
| 29 ms | 0.6 ms | 1.00 / 1.00 / 1.00 | 2.1 s |

Recall is measured against the exact scan on 10 probe articles ([`db/06_vector_index.sql`](db/06_vector_index.sql)). The probes are vectors from the indexed set itself, so this is an optimistic estimate. `ef_search` is set to 100 anyway, because HNSW returns at most `ef_search` rows and fusion asks for 20 per list.

### 3. Fusion: weighted Reciprocal Rank Fusion

BM25 scores and cosine distances are on different scales, so the fusion uses ranks instead:

$$\text{RRF}(d) = \frac{w_\text{kw}}{k + r_\text{kw}(d)} + \frac{w_\text{sem}}{k + r_\text{sem}(d)}$$

A list that doesn't contain $d$ contributes 0. The weights are exposed in the API and as a slider in the UI.

The textbook setting ($k = 60$, deep candidate lists) performed poorly here. With 90% of articles unembedded, a missing semantic rank usually means "can't see it", not "isn't relevant". With $k = 60$, an article ranked mediocre in both lists outscores a confident #1 in one list. A small grid on known-answer queries ([`db/08_hybrid_search.sql`](db/08_hybrid_search.sql)) gave the defaults $k = 10$ and 20 candidates per list. Position of the expected article (lower is better):

| `rrf_k` | pool | Bioluminescence | Louis Armstrong | Apollo 13 | Volcano | Einstein | "mountain that explodes" |
|---|---|---|---|---|---|---|---|
| 60 | 50 | 13 | 8 | 4 | 1 | 1 | 12 |
| 60 | 20 | 10 | 5 | 4 | 1 | 1 | 12 |
| **10** | **20** | 10 | **4** | **2** | 1 | 1 | 12 |

### 4. Reranking: cross-encoder

The bi-encoder embeds query and article independently, which is fast and indexable but coarse. A cross-encoder ([`cross-encoder/ms-marco-MiniLM-L6-v2`](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2), trained on MS MARCO) reads query and passage *together*, so every query token attends to every passage token. It has no index, so it only re-scores the top 30 fused candidates. Each candidate is presented as title + first 1,500 characters (within the model's 512-token limit). The API releases its database connection before reranking, so the ~0.7 s of model time doesn't hold a pooled connection.

## Evaluation

**Query set.** [`eval/queries.json`](eval/queries.json): 32 hand-written queries in three types:
- **named entity** (10), e.g. *"Mozart"*
- **natural-language question** (10), e.g. *"who discovered penicillin"*
- **description / paraphrase** (12), e.g. *"giant ocean wave caused by an earthquake"*: these share little vocabulary with the target article.

Each query lists every article whose main topic answers it. Labels were fixed before the runs.

**Metrics.** Hit@1 and Hit@10 (share of queries with a relevant article at rank 1 / in the top 10) and MRR@10. Reproduce with `python scripts/evaluate.py --details`.

**MRR@10 by query type:**

| Method | Named entity (n=10) | Question (n=10) | Description (n=12) |
|---|---|---|---|
| Keyword | 0.713 | 0.450 | 0.167 |
| Semantic | 0.710 | **0.783** | 0.507 |
| Hybrid | 0.820 | 0.606 | 0.381 |
| Hybrid + rerank | **0.950** | 0.767 | **0.542** |

### Findings

1. **Lexical and dense retrieval fail on different queries.**
   - BM25 matches semantic search on named entities (0.713 vs 0.710) but collapses on descriptions (0.167). For *"the war between the north and south in america"*, BM25 doesn't put American Civil War in its top 10 at all, while semantic search ranks it first.
   - Dense retrieval can't find what it can't see. *Louis Armstrong* (114 words, no embedding) is invisible to it, while BM25 ranks it first.

2. **Fusion maximises recall but not precision.** Hybrid has the best Hit@10 (0.94) and the best named-entity MRR, but a lower overall MRR than semantic alone (0.588 vs 0.657). RRF rewards agreement: on descriptive queries, keyword search adds plausible-looking noise, which pushes semantic search's correct #1 down to #3–#5. Fusion reliably gets the answer *into* the list but not to the top.

3. **Reranking turns recall into precision.**
   - The cross-encoder raises MRR@10 from 0.588 to 0.740 and Hit@1 from 0.44 to 0.62, with the largest gain on named entities (0.820 → 0.950).
   - In the screenshot above, it moves *Neil Armstrong* from fused position 7 to 1 and demotes *Moon landing conspiracy theories* from 1 to 9. Both retrievers liked that article; the reranker read it and found that it doesn't answer the question.
   - It costs ~0.7 s per query and one Hit@10 regression (*"flying machine with wings and engines"*).

4. **Two queries defeat every method.** *"why do apples fall to the ground"* (target: Gravity / Isaac Newton) needs world knowledge that no candidate passage states directly. *"mountain that explodes"* (target: Volcano) never surfaces the Volcano article in any top-10 list.

### Threats to validity

- **Small, single-annotator query set.** 32 queries can show large differences, but not small ones. MRR differences under ~0.05 shouldn't be read as meaningful.
- **Coverage bias in favour of dense retrieval.** 31 of the 32 queries have a target article with an embedding, but only 10.3% of the corpus does. For the long tail of short articles, the semantic numbers here overstate real performance, and keyword search (and therefore hybrid) matters more than the table suggests.
- **Parameters were tuned on overlapping queries.** `rrf_k`, pool size and the title weight were chosen on a handful of queries, some of which are also in the evaluation set.

### Latency

Warm, per query, end to end, 4 vCPUs (Xeon @ 2.3 GHz), no GPU:

| Method | Median | p90 |
|---|---|---|
| Keyword | 47 ms | 73 ms |
| Semantic | 9 ms | 11 ms |
| Hybrid | 62 ms | 80 ms |
| Hybrid + rerank (30 candidates) | 768 ms | 1,050 ms |

Reranking dominates: about 25 ms per candidate on a CPU. `rerank_depth` trades quality for latency.

## Qualitative comparison

**Exact names favour keyword search.** For "Apollo 13", BM25 ranks the mission and the film first. Semantic search returns the *neighbourhood* (Lunar Module, Saturn V, other missions) and puts Apollo 13 itself at #10.

| Keyword: "Apollo 13" | Semantic: "Apollo 13" |
|---|---|
| ![Keyword search for Apollo 13: Apollo 13 is the top result](docs/keyword-apollo-13.png) | ![Semantic search for Apollo 13: related Apollo articles, Apollo 13 itself is not near the top](docs/semantic-apollo-13.png) |

**Fusion weights.** For "first person to land on the moon", balanced RRF puts an article both lists half-like at #1 (*Moon landing conspiracy theories*). Leaning toward semantic (w_kw = 0.4, w_sem = 1.6) promotes *Apollo 11* to #1 and *Neil Armstrong* into the top four. The reranked result is at the top of this page.

| Balanced (1.0 / 1.0) | Leaning semantic (0.4 / 1.6) |
|---|---|
| ![Hybrid search, balanced weights](docs/hybrid-search.png) | ![Hybrid search leaning semantic: Apollo 11 first](docs/hybrid-leaning-semantic.png) |

Every result shows its rank in each list (`keyword #14`, `semantic #1`), and when reranked, how far it moved (`was #7 ↑6`). So every ranking decision can be explained from the UI.

## Limitations and future work

- **Embed the full corpus.** Covering all 241,787 articles (about 10× as many vectors) would remove the coverage bias above and give the reranker better candidates.
- **Passage-level indexing.** Articles are represented by their opening 1,500 characters. Splitting into passages and indexing each one would find answers that appear deep in long articles.
- **Larger evaluation.** A few hundred queries with graded relevance (nDCG), and ideally more than one annotator.
- **Faster reranking.** A quantised or ONNX cross-encoder, a GPU, or adaptive depth (rerank fewer candidates when the fused top results agree).
- **Query-adaptive fusion.** Results by query type suggest weighting keyword higher for short entity-like queries and semantic higher for long descriptive ones.

## Reproducing step by step

The [quick start](#quick-start) does all of this automatically. To run each stage by hand (for development, the evaluation, or the SQL lessons in `db/`), you need Docker and Python 3.11+. The database image (PostgreSQL 17 with pg_textsearch 1.5.1 and pgvector 0.8.7) is pinned by digest.

```bash
docker compose up -d                                                    # ~4 GB image on first start
docker exec -i wiki-search-db psql -U postgres -d wiki < db/schema.sql  # PowerShell: Get-Content db/schema.sql | docker exec -i ...

python -m venv .venv && source .venv/bin/activate                       # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt

python scripts/load.py        # 241,787 articles (~20 s; --limit 1000 for a quick test)
python scripts/embed.py       # 25,000 embeddings (~10-20 min on a laptop CPU); resumable

for f in 05_keyword_search 06_vector_index 07_semantic_search 08_hybrid_search; do
  docker exec wiki-search-db psql -U postgres -d wiki -f /db/$f.sql
done

python scripts/evaluate.py --details    # the evaluation above
uvicorn app:app                         # search UI at http://127.0.0.1:8000
```

## API

| Endpoint | Description |
|---|---|
| `GET /search?q=…&mode=hybrid&k=10` | `mode`: `hybrid` (default), `keyword` or `semantic`. Hybrid takes `kw_weight` and `sem_weight` (0–5, default 1). |
| `GET /search?q=…&rerank=true&rerank_depth=30` | Any mode, reranked by the cross-encoder. Results gain `rerank_score` and `original_rank`. |
| `GET /health` | Corpus size, embedded count, extension versions, model names |
| `GET /docs` | OpenAPI documentation |

Responses include per-stage timings (`embed`, `rerank`, `total`). Snippets are returned as `{text, match}` segments, so clients can highlight matches without ever treating article text as HTML.

## Repository layout

| Path | Contents |
|---|---|
| `Dockerfile`, `docker-compose.yml` | Packaged app: database, one-off setup job and API (`--profile app`) |
| `app.py` | FastAPI service: query embedding, reranking, search UI |
| `static/index.html` | Search UI (no framework, no build step) |
| `db/app/*.sql` | Indexes and the `search_keyword` / `search_semantic` / `search_hybrid` functions, as applied by the setup job |
| `db/05`–`08_*.sql` | The same indexes and functions as step-by-step lessons, with demo queries and timings |
| `db/02`–`04b_*.sql` | Ablations: built-in full-text search vs BM25, title-weighting strategies |
| `eval/queries.json` | Labelled evaluation queries |
| `scripts/evaluate.py` | Quality and latency evaluation |
| `scripts/setup.py` | Setup job: table, data, embeddings, indexes; skips steps already done |
| `scripts/load.py`, `scripts/embed.py` | Data loading and embedding |
| `scripts/search.py`, `scripts/rerank_demo.py` | Command-line search and a reranking walkthrough |
| `notes.md` | Development notes |

## Learning resources

I built this project while learning from:

- [LLM Engineering: Master AI and Large Language Models](https://www.udemy.com/course/llm-engineering-master-ai-and-large-language-models/) (Udemy course)
- [PostgreSQL Hybrid Search Course – Keyword (BM25) + Vector Retrieval](https://youtu.be/kT7nXO32L-Q) (YouTube)
- [Vector Databases Full Course for Beginners – Embeddings, Similarity Search & ChromaDB](https://youtu.be/lR931Iz8Z6U) (YouTube)
- [beaucarnes/wikisearch](https://github.com/beaucarnes/wikisearch), the reference implementation I followed and then extended

## License and data

Article text is from [Simple English Wikipedia](https://simple.wikipedia.org), licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
