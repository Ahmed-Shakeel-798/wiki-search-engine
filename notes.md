# PostgreSQL Hybrid Search Course – Keyword (BM25) + Vector Retrieval

## Lesson 01: Setup, Concepts & Data Loading (Flashcards)

### Tools & Concepts

**Q: Which extensions does the course use?**\
A: **`pg_textsearch`** for keyword search ranked with **BM25**, and **`pgvector`** for storing and searching **vector embeddings**.

**Q: What is the difference between matching and ranking?**\
A: **Matching** decides *which* documents qualify. **Ranking** decides the *order* they appear in.

**Q: How does `pg_textsearch` do matching and ranking?**\
A: **Boolean conditions** decide which rows qualify, and the **BM25 score** orders them.

**Q: What is BM25?**\
A: **BM25 (Best Matching 25)** is a ranking formula that scores how relevant a document is to a keyword query. It is the standard ranking method in Elasticsearch and Lucene. Its score depends on three factors:
1. **Term frequency:** a word that appears more often scores higher, but each repeat adds less (saturation).
2. **Inverse document frequency:** rare words count for more than common ones.
3. **Length normalization:** a short, focused document beats a long one that mentions the word once.

### Table Design

**Q: Why use Wikipedia's IDs instead of generating our own?**\
A: Every row traces back to its source article, and re-running the loader can't create duplicates, because the same article always gets the same ID.

**Q: Why are the text columns `NOT NULL`?**\
A: An article with no title or body is broken data. Postgres rejects it at load time, so it never reaches search results.

**Q: Why store `word_count` instead of calculating it on each query?**\
A: It's used to sort articles and pick the 25k longest ones to embed. Counting the words in 241k articles on every query would be slow.

**Q: Why is the `embedding` column `vector(384)`?**\
A: 384 is exactly the size of the model's output, so Postgres rejects a vector of the wrong length. The column starts as NULL, which costs almost nothing, and the embedding script fills it in later.

**Q: What does the 384-number vector represent?**\
A: The overall *meaning* of the **whole article**, as one vector per row. It is not one vector per word. Texts with similar meanings get vectors that are close together.

**Q: What is the input limit of embedding models, and how is it handled?**\
A: Embedding models accept only a limited length of text, and anything beyond the limit is cut off, so a long article's vector mostly reflects its opening. The fix is **chunking**: split the article into pieces and embed each piece separately.

### Search Indexes

**Q: What is a search index?**\
A: A database index built for a special kind of lookup:
- **BM25 index:** an **inverted index** that maps each word to the articles containing it.
- **Vector index (HNSW or IVFFlat):** finds the nearest vectors without comparing the query against every row. It is **approximate**: very fast, but it can occasionally miss a true best match.

**Q: What happens to queries without a search index?**\
A: Every query scans the whole table. Indexes keep queries fast as the data grows.

**Q: Are indexes updated when the data changes?**\
A: Yes. Postgres updates them automatically on every insert, update and delete, which slows down writes.

**Q: Why build the indexes after the bulk load?**\
A: Building an index once over the finished data is much faster than updating it 241k times during the load.

### Data Loading Patterns

**Q: Why pin the dataset version and verify its checksum?**\
A: Pinning a fixed snapshot makes results **reproducible**. Checking the checksum catches corrupted or unexpected files before anything is loaded.

**Q: Why read the data in batches?**\
A: Reading a fixed number of rows at a time (here, 2,000) keeps memory use constant, whatever the file size.

**Q: Why use `COPY` instead of `INSERT` for bulk loads?**\
A: `COPY` streams many rows in one command and is much faster than thousands of separate `INSERT`s.

**Q: Why load into a staging table first?**\
A: Rows go into a temporary table, then they are merged into the real table, skipping IDs that already exist (`INSERT ... ON CONFLICT DO NOTHING`). This makes the loader **idempotent**: running it twice gives the same result as running it once.

**Q: Why do the merge in a single transaction?**\
A: For **atomicity** (the "A" in ACID): if anything fails, everything is rolled back, so the table is never left half-loaded.

**Q: Why run `ANALYZE` after a large load?**\
A: It refreshes the statistics that the **query planner** uses to choose execution plans. Stale statistics can lead to slow plans.

**Q: What is the NUL-character gotcha?**\
A: Postgres `text` columns can't store NUL (`\0`) characters. Strip them from the data before loading, or the load fails.

## Lesson 02: Built-in Full-Text Search (Flashcards)

**Q: What does `to_tsvector()` do?**\
A: Turns document text into **lexemes**: lower-cased, stemmed, with stop words removed. For example, "erupted" and "eruptions" both become `erupt`, and "the" is dropped.

**Q: What does `plainto_tsquery()` do?**\
A: Turns the user's search text into a query condition, joining the words with `&` (AND). Use `websearch_to_tsquery()` for phrases and `OR`.

**Q: What does `@@` do?**\
A: It is the match operator: it returns true if a `tsvector` satisfies a `tsquery`.

**Q: What does `ts_rank()` do?**\
A: Scores how relevant each matching row is, based on lexeme frequency. It doesn't understand meaning.

**Q: What is a GIN index?**\
A: A **Generalized Inverted Index**: it maps each lexeme to the rows that contain it, so matching becomes a lookup instead of a full table scan.

**Q: Does GIN speed up ranking?**\
A: No. It speeds up **matching** only. `ts_rank()` still scores *every* matching row, and the results are then sorted before `LIMIT` applies. This is slow when a query matches many rows. In `EXPLAIN ANALYZE`, look for a `Bitmap Index Scan` followed by a `Sort`.

**Q: What are the trade-offs of a GIN index?**\
A: Reads get faster. Writes get slower, because the index must be updated too, and the index takes extra disk space.

**Q: What are the weaknesses of built-in full-text search?**\
A:
- **The AND problem:** every word must appear, so one extra word in the query can hide a relevant article.
- **Stemming limits:** "volcanic" and "volcano" become different lexemes, so they don't match. Semantic search fixes this.

**Q: How does full-text search differ from `=` and `LIKE`?**\
A:

| | `=` | `LIKE '%word%'` | Full-text search (`@@`) |
|---|---|---|---|
| Matches | The whole value exactly | Any substring | Whole words (lexemes) |
| Stemming ("erupted" finds "eruption") | No | No | Yes |
| Case-insensitive | No | No (use `ILIKE`) | Yes |
| Ranking | No | No | Yes (`ts_rank`) |
| Index | B-tree | A leading `%` can't use a B-tree, so it scans the whole table (`pg_trgm` + GIN can help) | GIN |

- `LIKE '%cat%'` also matches "category". Full-text search matches whole words only.

**Q: Why use `SET maintenance_work_mem` before `CREATE INDEX`?**\
A: It gives the index build more memory, which makes it faster.

## Lesson 03: BM25 Index (Flashcards)

**Q: Why do we need a BM25 index when we already have a GIN index?**\
A: GIN finds the articles that **match**. A BM25 index finds the articles that match **best**. GIN stores no information about relevance.

**Q: What are the three problems with GIN + `ts_rank`?**\
A:
1. **Every match is scored:** to return the top 10, Postgres runs `ts_rank()` on *every* matching row and then sorts them all.
2. **Weak ranking:** `ts_rank` looks only inside each article. It doesn't weight rare words more (no IDF) and doesn't properly correct for long articles.
3. **All words must match:** with AND, one missing word drops a good article. Switching to OR adds even more rows to score.

**Q: What does a BM25 index store that GIN doesn't?**\
A: The statistics needed for ranking: how often each word appears in each article, how many articles contain each word (for IDF), and each article's length compared with the average.

**Q: Why does a BM25 query need no `Sort` step?**\
A: The scores are built into the index, so it reads results in best-first order and **stops after the top k**. The **Block-Max WAND** algorithm skips whole blocks of articles that can't reach the top k.

**Q: Do we still need the GIN index?**\
A: No. `pg_textsearch` can also do exact filtering with `@@` through the BM25 index, so the GIN index only takes disk space. It is dropped in lesson 04.

## Lesson 04: Searching Title + Body (Flashcards)

**Q: What was the problem with indexing only the body?**\
A: Title matches were ignored, so "Apollo 13" ranked 5th for its own name.

**Q: Which four versions were compared?**\
A:
- **A:** body only.
- **B:** title + body glued together into one index.
- **C:** the title repeated 3 times + body.
- **D:** body and title scored *separately*, then combined: `body_score + w × title_score`.

**Q: Which version won, and why did C barely help?**\
A: **D.** BM25 scores a text as one blob and penalizes long texts, so a 2–3 word title gets drowned out by a long body, even when it's repeated. Scoring the title on its own lets a matching title stand out. It is the only version that put "Apollo 13" and "Volcano" first.

**Q: What is an expression index?**\
A: An index built over an expression, such as `(title || ' ' || body)`, instead of a column, so no extra copy of the text is stored. A query must repeat the **exact same expression** for Postgres to use it.

**Q: Why does D need a candidate step?**\
A: An index can only return rows in the order of the **one score it was built for**. D's combined score is calculated at query time, so no index knows its order. Without a candidate step, D would have to score all 241k articles.

**Q: What is "retrieve, then re-rank"?**\
A: 1. Ask an index for a short list of likely candidates (fast). 2. Compute the expensive score only for those candidates. Almost every search engine works this way.

**Q: What does re-ranking cost?**\
A: About 100 ms instead of about 1 ms, because scoring a candidate outside an index scan re-reads its full text.

## Lesson 04b: Tuning the Title Weight (Flashcards)

**Q: What is the trade-off in the title weight `w`?**\
A: It is a dial between two kinds of search:
- **Title searches** ("Apollo 13") need a high `w`.
- **Topic searches** ("jazz trumpet new orleans") break with a high `w`, because one shared title word wins (Trumpet, Jazz, Utah Jazz).

**Q: Which weight was chosen, and how?**\
A: **0.5**, the smallest weight that still gets the title searches right. At 0.5 the title breaks ties but doesn't win on its own.

**Q: Where do the candidates come from now?**\
A: The top 100 from the **body index** `UNION` the top 100 from the **title index**, instead of index B.
- The scoring needs the body and title indexes anyway, for their separate statistics, so this uses **2 indexes instead of 3** and saves 107 MB.
- It catches title matches that B's diluted ranking misses.
- The cost is re-scoring up to 200 rows instead of 100, usually fewer because the lists overlap.
- `UNION` (not `UNION ALL`) removes the articles found by both.

**Q: What can't keyword search fix?**\
A:
- **Meaning:** "animals that make their own light" never finds *Bioluminescence*, because the article uses different words. "animals" is even stemmed to `anim` and matches "Animator". Semantic search fills this gap.
- **Near-ties:** "Albert Einstein Square" beats "Albert Einstein", because its short body is focused on Einstein. A possible fix is a bonus for an exact title match.

## Lesson 05: Final Keyword Search Function (Flashcards)

**Q: Which indexes were kept and which were dropped?**\
A: Kept: `articles_body_bm25` and `articles_title_bm25`. Dropped: GIN, B and C, which freed about **326 MB**.

**Q: What is `search_keyword()`, and why is it a stored function?**\
A: The final search, stored permanently in the database: `search_keyword(q, k, title_weight, pool)`. Any client (psql, FastAPI) can call it with `SELECT * FROM search_keyword('...')`. Its parameters have defaults, and `pool` sets the number of candidates per index: lower is faster.

**Q: Which edge cases does it handle?**\
A:
- **No word matches:** the score is 0, so those rows are filtered out (`score < 0`) instead of returning random rows.
- **Empty query:** returns nothing instead of an error.
- **Ties:** sorted by `score, id`, so the result order is always the same.

**Q: How are snippets made?**\
A: `ts_headline()` picks the passages that contain the query words and marks each match. To highlight every query word, even when some are missing, the `&` (AND) in the tsquery is swapped for `|` (OR). Snippets re-read the body, so they're built only for the final `k` rows.

**Q: Why mark matches with `[[ ]]` instead of `<b>` tags?**\
A: Article text is **untrusted**. The frontend escapes the text first and only then turns `[[ ]]` into highlighting, which prevents **HTML injection (XSS)**.

**Q: What does `STABLE` mean on a function?**\
A: The function doesn't modify the database and returns the same result for the same inputs within one query, which lets the planner optimize calls to it.

## Embeddings: Semantic Search Basics (Flashcards)

**Q: How is a local embedding model different from the OpenAI embeddings API?**\
A: The model (`all-MiniLM-L6-v2`) is downloaded once from **Hugging Face** and then runs on your own CPU. It's free, nothing is sent over the internet, and there are no rate limits. The trade-off is a smaller, weaker model than OpenAI's.

**Q: What do Hugging Face, sentence-transformers, PyTorch and NumPy each do?**\
A:
- **Hugging Face:** a site like GitHub, but for AI models and datasets.
- **sentence-transformers:** the library that loads the model and runs `model.encode()`.
- **PyTorch:** runs the neural network underneath.
- **NumPy:** the array format the vectors come back in, used for maths on them in Python.

**Q: What does `model.encode(text)` do, step by step?**\
A:
1. **Tokenize:** splits the text into word pieces ("fireflies" → `fire` + `##flies`) and maps each piece to an ID.
2. **Network:** outputs one 384-number vector *per token*. Each token's vector depends on its context.
3. **Pooling:** averages the token vectors into one vector for the whole text.
4. **Normalize:** scales the vector to length 1.

**Q: Can you tokenize the text yourself and pass the tokens to the model?**\
A: Yes, but the **tokenizer must come from the same model**. Token IDs mean different word pieces to different models.

**Q: What is cosine similarity, and how does it relate to cosine distance?**\
A: Cosine similarity measures how closely two vectors point in the same direction. For vectors of length 1, it's simply the **dot product**. pgvector's `<=>` operator returns **cosine distance** = `1 − similarity`, so smaller means closer.

**Q: What does semantic search do that keyword search can't?**\
A: It matches **meaning, not words**. "animals that make their own light" finds *Bioluminescence* even though they share no words. It is fuzzy, though: it can be fooled by surface overlap such as "Light pollution". That's why it's combined with BM25.

**Q: Why embed only the title + start of each article?**\
A:
1. The model reads at most **256 tokens** (about 200 words) and silently cuts off the rest.
2. Averaging a whole long article gives a blurry vector that is close to every topic and very close to none.
3. A Wikipedia article's lead section is already a summary of the article.
4. It's faster: embedding time grows faster than the text length.

**Q: What is lost by embedding only the start, and how is that fixed?**\
A: Topics mentioned only deep in an article are invisible to semantic search. BM25 still reads the full body, which helps in hybrid search. The full fix is **chunking**: embed many passages per article.

**Q: How does `embed.py` work?**\
A:
- **Cohort:** the 25k longest articles. It selects the cohort *first*, then skips articles that already have a vector, so a re-run doesn't drift onto new articles.
- **Batches:** 64 articles per `model.encode()` call, which is much faster than one call per article.
- **Trim in SQL:** `left(body, 1500)` trims the text inside Postgres, so whole articles never travel over the connection.
- **Resumable:** each batch is committed immediately, and `UPDATE ... WHERE embedding IS NULL` never overwrites a vector. A crash loses nothing, and a re-run continues where it stopped.

## Lesson 06: HNSW Vector Index (Flashcards)

**Q: Why does the vector column need an index?**\
A: Without one, search is **exact (brute force)**: compute the distance to *every* vector, sort, then take the top k. That's always correct, but slow at scale. A **B-tree can't help**, because 384-dimensional points can't be sorted along one line.

**Q: How does HNSW work?**\
A: **HNSW (Hierarchical Navigable Small World)** is a graph in which every vector is linked to its nearest neighbours, across layers from sparse to dense. A search starts in the sparse top layer, keeps hopping to whichever neighbour is closer to the query, and drops down a layer when it can't get closer. It visits a few hundred nodes instead of all of them.

**Q: What is the trade-off with HNSW?**\
A: It is **approximate**: much faster, but it can occasionally miss a true neighbour. Accuracy is measured as **recall**: how many of the true top k the index returned.

**Q: What are HNSW's settings?**\
A:
- `vector_cosine_ops`: builds the graph for cosine distance, so it serves `<=>` queries.
- `m`: links per node.
- `ef_construction`: how carefully neighbours are chosen during the build.
- `hnsw.ef_search`: candidates tracked during a query. Higher means better recall but slower queries.

**Q: What were the results?**\
A: Exact search took about 35 ms (`Seq Scan` + `Sort`). With HNSW it took about 0.5 ms (`Index Scan`, no `Sort`), roughly **70× faster**. Recall was 10/10 at every `ef_search` value. At 25k vectors the graph rarely errs; tuning matters at millions of vectors. The index takes about 49 MB.

**Q: What were the gotchas?**\
A:
- **Docker shared memory:** containers get only 64 MB by default, so the index build failed with "No space left on device". The fix was `shm_size: 1gb` in `docker-compose.yml`.
- **The query vector must be a fixed value:** a vector taken from a subquery stops Postgres from using the index, so it silently runs an exact search. Pass the vector in as a parameter, which is how the app will send it.

## Lesson 07: Semantic Search Function (Flashcards)

**Q: How is the work split between Python and Postgres?**\
A: **Python** embeds the user's query into a vector, because Postgres can't run the model. **Postgres** finds the nearest stored vectors using the HNSW index, via `search_semantic(query_vector, k)`.

**Q: Why keep the model name in one shared `settings.py` file?**\
A: Queries and articles must be embedded by **exactly the same model** (and the same pinned version), or their vectors can't be compared. Keeping the name in one place stops them drifting apart.

**Q: What is the `ef_search` gotcha?**\
A: HNSW can return **at most `ef_search` rows**, which defaults to 40, so asking for 50 results silently gives you 40. The function sets `SET hnsw.ef_search = 100` for its own duration only.

**Q: What does `search_semantic()` return?**\
A: **Similarity** = `1 − distance`, which is easier to read because higher is better. Its snippet is the start of the body, the same text the article's vector was made from. Semantic search has no "matched words" to highlight.

**Q: Where does semantic search lose to keyword search?**\
A:
- **Coverage:** only the 25k longest articles have vectors, so short ones like *Louis Armstrong* are invisible to it.
- **Exact names and numbers:** "Apollo 13" sits close to every Apollo mission. Embeddings capture topics, not identifiers.

**Q: Where does semantic search win?**\
A: When the query describes the meaning without using the article's words. For example, "animals that make their own light" finds *Bioluminescence*, where keyword search returns *Animator*.

**Q: Why is hybrid search the next step?**\
A: Each method fails where the other is strong:

| | Keyword (BM25) | Semantic |
|---|---|---|
| Names, numbers, exact terms | ✅ | ❌ |
| Meaning without shared words | ❌ | ✅ |
| Coverage | all 241k | 25k longest |

Merging both result lists, for example with **reciprocal rank fusion**, covers each method's blind spots.

**Q: Where does the query time go?**\
A: Loading the model takes a few seconds, once. After that, embedding a query takes about 10–200 ms and the database part under 10 ms. The FastAPI app loads the model **once at startup**, so each search pays only the embedding time.

## Lesson 08: Hybrid Search with RRF (Flashcards)

**Q: What is hybrid search?**\
A: It runs keyword (BM25) and semantic search on the same query, then merges the two ranked lists into one, so each method covers the other's blind spots.

**Q: What is Reciprocal Rank Fusion (RRF)?**\
A: Each article gets points from every list it appears in: `points = 1 / (rrf_k + rank)`. A list it's missing from adds 0. The article's total decides its final position.
- Example with `rrf_k = 10`: keyword #14 + semantic #3 = 1/24 + 1/13 = 0.042 + 0.077 = **0.119**.

**Q: Why does RRF use ranks and not scores?**\
A: BM25 scores (e.g. −17.6) and cosine similarities (e.g. 0.515) are on unrelated scales, and the scales change from query to query, so adding them is meaningless. Ranks are always comparable.

**Q: What does RRF reward?**\
A: **Agreement.** An article found by both methods usually beats one that is #1 in only one list. That's normally a good signal, but deep, weak agreements (keyword #45 + semantic #25) can beat a confident #1 that the other method couldn't see.

**Q: What does `rrf_k` control?**\
A: How quickly points shrink with rank.
- **60 (the textbook default):** #1 = 1/61 and #20 = 1/80, almost the same, so agreement dominates.
- **10 (ours):** #1 = 1/11 and #20 = 1/30, so a strong top rank counts clearly more.

**Q: What is the pool?**\
A: How many candidates *each* method hands to the fusion step (here, 20). An article outside a method's top 20 counts as **not found** by it. It's a trade-off:
- **Too small:** misses mid-ranked agreements. Bioluminescence at keyword #14 only got keyword credit because the pool was 20.
- **Too large:** lets in deep, weak "agreements", which is how Louis Armstrong got buried at pool 50.

**Q: Why were pool = 20 and `rrf_k` = 10 chosen instead of the textbook 50 and 60?**\
A: They were **measured** on test queries with known answers. Here, the textbook settings let weak agreements win, which hit especially hard because 216k articles have no vector: "semantic didn't find it" often just means "semantic couldn't see it". Tune with your data, not the book.

**Q: What are `kw_weight` and `sem_weight`?**\
A: Multipliers on each list's points: `total = kw_weight/(rrf_k + kw_rank) + sem_weight/(rrf_k + sem_rank)`. Both default to 1, which is plain RRF. Raise one to trust that method more. Leaning on semantic helps descriptive queries but hurts name searches like "Apollo 13". A UI slider, or automatic weights based on the query type, can handle this.

**Q: How did Bioluminescence show up for "animals that produce light", when it didn't for "animals that make their own light"?**\
A: The article says "living things **produce light**". With "produce", keyword search also found it (#14, inside the pool). Both methods agreed (keyword #14 + semantic #3), so RRF lifted it to #3. With "make their own", only semantic found it, and one mid-list rank wasn't enough.

**Q: What can't RRF fix?**\
A: An article ranked mid-list by only **one** method loses to articles that both methods half-like. A good short article with no vector (e.g. *Phengodidae*, glowing beetles) can't get semantic credit at all. Those are **coverage** and **ordering** problems, which need other fixes.

**Q: Would a better embedding model improve semantic search?**\
A: Yes, but quality comes from **how the model was trained**, not from the number of dimensions. Stronger models (`bge-base`, `e5-base`, OpenAI `text-embedding-3-small`) give finer meaning, accept longer inputs, and are often trained on query–document pairs, sometimes with `"query:"` / `"passage:"` prefixes.
- **Costs:** slower embedding, about 2× the storage at 768 dimensions, and slower query embedding.
- **Here,** the cheaper first fix is **more coverage**, embedding all 241k articles. The misses came from missing vectors, not a weak model.

**Q: What is a bi-encoder vs a cross-encoder?**\
A:
- **Bi-encoder** (our semantic search): embeds the query and each article **separately**, then compares the vectors. It's fast because article vectors are precomputed, but the model never sees the two together.
- **Cross-encoder** (a reranker): reads the query and one article **together** and outputs a relevance score. It's much more accurate, but nothing can be precomputed, so it's too slow for 241k articles.

**Q: How does reranking fit into the pipeline?**\
A: Fast retrieval first, then slow, accurate scoring of only the top results:

```
keyword (BM25) ──┐
                 ├→ RRF → top 30 → cross-encoder scores each pair → re-sort → top 10
semantic (HNSW) ─┘
```

For example, `cross-encoder/ms-marco-MiniLM-L-6-v2` scores 30 pairs in about 100–300 ms on a CPU. A reranker only **re-orders** what it's given: it fixes **ordering**, while more coverage fixes **finding**.

## FastAPI Search API (Flashcards)

**Q: How is the work split between Postgres and the API?**\
A: All the search logic lives in Postgres (`search_keyword`, `search_semantic` and `search_hybrid`). The API only does what Postgres can't: it embeds the query, validates the input, and shapes the results into JSON.

**Q: What is FastAPI's `lifespan`, and what goes in it?**\
A: Code that runs **once at startup** (before the `yield`) and once at shutdown (after it). Slow setup goes there, so requests don't pay for it:
- **Load the model** and run one **warm-up** encode, because the first encode is slow.
- **Open a connection pool** with `open(wait=True)`, so the server fails at startup if Postgres is down, instead of on the first search.

**Q: What is a connection pool, and why use one?**\
A: A set of database connections (here 1–4) that stay open and are lent to each request. Opening a new connection for every request is slow, and `max_size` caps how many searches hit Postgres at the same time.

**Q: How does FastAPI validate input?**\
A: Rules are declared in the function signature, such as `Query(ge=1, le=50)` or `Literal["hybrid", "keyword", "semantic"]`. FastAPI checks them **before your code runs** and returns a **422** error with a clear message if they fail.

**Q: Why are snippets returned as parts instead of HTML?**\
A: `[{"text": "Apollo", "match": true}, {"text": " Lunar Module...", "match": false}]`. The page inserts every part as **plain text** and only styles the parts where `match` is true. Article text is untrusted, so it's never treated as HTML, which prevents **XSS**.

### Sync vs Async

**Q: Does sync mean blocking?**\
A: Yes. A **blocking** (sync) call stops the thread until it's done. A **non-blocking** (async) call is `await`ed, which lets the thread do other work while it waits.

**Q: How does FastAPI run `def` vs `async def` endpoints?**\
A:
- **`async def`** runs directly on the single **event loop** thread, which switches between tasks at each `await`.
- **`def`** is sent to a **thread pool** of about 40 workers, so a blocking call only holds up its own thread.

**Q: Is the whole sync function offloaded to a thread, or each blocking call inside it?**\
A: **The whole function.** FastAPI runs the entire endpoint, start to finish, on one worker thread, roughly `await run_in_threadpool(search, ...)`. To the event loop it is a single `await`.

**Q: What happens if you put blocking code inside `async def`?**\
A: There's no `await`, so the function never gives the thread back. It runs on the one event-loop thread, so **the whole server freezes**: every other request waits, even `/health`. `async` doesn't *make* code non-blocking; it only *allows* it.

**Q: Why are this app's endpoints `def` and not `async def`?**\
A: Both slow steps block:
- `model.encode()` is pure CPU work, so there's nothing to `await`.
- psycopg's `ConnectionPool` is the sync version.

The rule: **if you can't `await` everything, use `def`.** Async is worth it for many slow waits, such as thousands of connections or slow external APIs.

**Q: Does `await` let the code after it keep running?**\
A: **No.** `await` pauses its function, and whatever awaited that function, until the result is ready. Code in the **same chain stays in order**. What `await` frees is the **event loop**, which runs *other, independent* tasks meanwhile, such as other users' requests.

**Q: What does calling an async function without `await` do?**\
A: Nothing runs. It only creates a **coroutine** object, and Python warns "coroutine was never awaited". This is a common bug.

**Q: How do you run an async function in the background and continue straight away?**\
A: `task = asyncio.create_task(func(a, b))` starts it running alongside your code. You `await task` later, when you need the result.

**Q: Python has the GIL. Do threads still help with this workload?**\
A: Yes. The **GIL** lets only one thread run *Python* code at a time, but PyTorch releases it during its C++ maths and psycopg releases it while waiting for Postgres. So the threads really do overlap.

## Reranking & the Full Retrieval Pipeline (Flashcards)

**Q: What does the full search pipeline look like now?**\
A:
```
Python    embed the query (bi-encoder)                          ~15 ms
Postgres  search_hybrid: keyword + semantic + RRF → top 30      ~80 ms
Python    cross-encoder scores 30 (query, passage) pairs         ~800 ms
Python    sort by the reranker's score → top 10
```
Python handles the neural networks (embedder, reranker). Postgres handles retrieval and fusion.

**Q: How does this relate to RAG?**\
A: It is the **"R" (retrieval)** half of RAG. In a RAG system, the reranked top results become the **context** passed to an LLM to generate an answer. Better retrieval and ordering means the LLM sees more relevant passages and hallucinates less.

**Q: Why does hybrid search (including RRF) run inside Postgres and not in Python?**\
A: It needs **one round trip** instead of two, no unneeded rows are shipped to Python, every client (psql, API, scripts) gets the **same ranking**, and it can be tuned in SQL. Only the parts that need a neural network (embedding and reranking) run in Python.

**Q: What does a cross-encoder reranker do?**\
A: It reads the query and a passage **as one input** (`[CLS] query [SEP] passage [SEP]`), so every query word attends to every passage word, and it outputs a single relevance score. A bi-encoder never sees the two together, so it can't tell "an article *about* light" from "an article about *animals that make* light".

**Q: Which reranker was used, and what was it trained on?**\
A: `cross-encoder/ms-marco-MiniLM-L6-v2` (pinned to a revision). It was trained on **MS MARCO**: real Bing searches where people marked which passages answered the query. That makes it good at "does this passage *answer* the question?"

**Q: Why is reranking applied only to the top results?**\
A: A cross-encoder can't be precomputed or indexed; it runs the whole network **once per (query, passage) pair**. That's about 25 ms per pair on a CPU, so 30 pairs take about 800 ms, compared with about 100 ms for the whole hybrid search. **Retrieve cheaply, then rerank a few.**

**Q: Why retrieve 30 candidates when only 10 are returned?**\
A: The reranker can only promote what it reads. "Neil Armstrong" was hybrid #7 and became #1. The **rerank depth** (here 30, max 50) trades quality against latency.

**Q: What does the reranker read?**\
A: Title + the first 1,500 characters, the same text that was embedded. Display snippets are too short to judge relevance from.

**Q: What did reranking fix?**\
A: For "first person to land on the moon", hybrid ranked *Moon landing conspiracy theories* #1, because both lists liked it. The reranker read it, saw it doesn't answer the question, and moved *Neil Armstrong* from #7 to #1. It doesn't fix everything: "Utah Jazz" still sits at #6 for a jazz query.

**Q: With reranking on, what do RRF and the weights still do?**\
A: **RRF only decides who gets in**: which 30 candidates the reranker reads. The reranker then sorts them by its own score and ignores RRF completely. The weights still matter, because they shape that candidate list.

**Q: Where do the reranker's 30 candidates come from? Only HNSW?**\
A: No, from **both** indexes:
- **20 from keyword search:** `search_keyword(q, 20)`, built from the body and title BM25 indexes.
- **20 from semantic search:** `search_semantic(qv, 20)`, the 20 nearest vectors from the HNSW index.

They're merged with a `FULL JOIN` into up to 40 unique articles; overlaps count once, so it's often about 35. RRF scores them all.
- **Without reranking:** RRF keeps the top 10, and those are the results.
- **With reranking:** RRF keeps the top 30 (`rerank_depth`), and the reranker re-sorts them into the final 10.

The only difference is the `k` passed to `search_hybrid`. The pool (20 per method) and the candidates stay the same.

**Q: Do the keyword/semantic weights change which articles are candidates?**\
A: No. Each method still returns its top `pool` (20). The weights only change how those ≤40 articles are **ordered** by RRF.

**Q: Why release the database connection before reranking?**\
A: Reranking is about 800 ms of pure CPU work that doesn't need the database. Returning the connection to the pool first (with only 4 connections) lets other searches use it meanwhile. In general: hold shared resources only while you need them.

**Q: Why warm up the reranker with a realistic batch at startup?**\
A: A tiny warm-up input doesn't trigger all the one-off setup work, so the first real search still took 3.7 s. A realistic batch brought it down to 0.9 s.

**Q: What fixes "finding" vs "ordering"?**\
A: A reranker only **re-orders** what retrieval gives it. Articles with no vector (e.g. Louis Armstrong, Phengodidae) can still only be found by keyword search. **More coverage** (embedding all articles) fixes finding; **reranking** fixes ordering.
