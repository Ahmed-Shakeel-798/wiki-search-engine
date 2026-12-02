-- Lesson 06: the vector index (HNSW).
--
-- Needs: embeddings from scripts/embed.py (25,000 articles).
-- Run:   docker exec wiki-search-db psql -U postgres -d wiki -f /db/06_vector_index.sql
--
-- No Python needed: we use an article's OWN stored vector as the query,
-- i.e. "find the articles most similar in meaning to Volcano".
--
-- The query vector is fetched ONCE into a psql variable (:'qv') and pasted into the query
-- as a fixed value. That matters: an index scan needs the query vector up front. If it
-- came from a subquery joined row by row, Postgres could not use the index at all.

\timing on
\pset pager off

-- Start from a clean slate so step 1 really runs without an index.
DROP INDEX IF EXISTS articles_embedding_hnsw;

-- \gset stores the result columns into psql variables: here, :qv holds Volcano's vector.
SELECT embedding AS qv FROM articles WHERE title = 'Volcano' \gset

-- For the query PLANS we use a prepared statement with a parameter ($1) instead of pasting the
-- vector in: otherwise EXPLAIN prints all 384 numbers. force_generic_plan makes Postgres plan
-- it once for "any vector", which is also how an app's parameterised query is planned.
PREPARE nearest(vector) AS
  SELECT id FROM articles WHERE embedding IS NOT NULL ORDER BY embedding <=> $1 LIMIT 10;
SET plan_cache_mode = force_generic_plan;

-- ---------------------------------------------------------------------------
-- 1. Exact search, no index
--    <=> is cosine DISTANCE (0 = same direction, smaller = closer).
--    Postgres must compute the distance to EVERY stored vector, then sort them all.
-- ---------------------------------------------------------------------------
\echo '\n== 1. Articles most similar to "Volcano", NO index =='
SELECT a.title, round((a.embedding <=> :'qv'::vector)::numeric, 3) AS distance
FROM articles a
WHERE a.embedding IS NOT NULL
ORDER BY a.embedding <=> :'qv'::vector
LIMIT 10;

-- Look for "Seq Scan on articles" (reads every row) and a "Sort" over all ~25,000 vectors.
\echo '\n== Plan without index =='
EXPLAIN (ANALYZE, COSTS OFF) EXECUTE nearest(:'qv');


-- ---------------------------------------------------------------------------
-- 2. Build the HNSW index
--    vector_cosine_ops : the graph is built using cosine distance, so it serves <=> queries.
--                        (An index built for one distance can't serve another operator.)
--    m = 16            : each node links to ~16 neighbours per layer. More = better recall, bigger index.
--    ef_construction=64: how hard to look for good neighbours while building. More = better graph, slower build.
--    Rows with a NULL embedding (the other ~216k articles) are simply not in the graph.
-- ---------------------------------------------------------------------------
\echo '\n== 2. Building HNSW index (a minute or so) =='
SET maintenance_work_mem = '512MB';   -- HNSW builds much faster when the whole graph fits in memory
SET max_parallel_maintenance_workers = 4;
CREATE INDEX articles_embedding_hnsw ON articles
  USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);


-- ---------------------------------------------------------------------------
-- 3. Same query, with the index
--    Look for "Index Scan using articles_embedding_hnsw" and no big Sort.
-- ---------------------------------------------------------------------------
\echo '\n== 3. Same query, WITH the index =='
SELECT a.title, round((a.embedding <=> :'qv'::vector)::numeric, 3) AS distance
FROM articles a
WHERE a.embedding IS NOT NULL
ORDER BY a.embedding <=> :'qv'::vector
LIMIT 10;

\echo '\n== Plan with index =='
DEALLOCATE nearest;   -- throw away the plan made before the index existed, and prepare again
PREPARE nearest(vector) AS
  SELECT id FROM articles WHERE embedding IS NOT NULL ORDER BY embedding <=> $1 LIMIT 10;
EXPLAIN (ANALYZE, COSTS OFF) EXECUTE nearest(:'qv');


-- ---------------------------------------------------------------------------
-- 4. Speed vs accuracy: recall
--    HNSW is APPROXIMATE: it walks a graph and can miss a true neighbour.
--    recall@10 = how many of the TRUE top 10 the index returned (10/10 = perfect).
--
--    The "true" top 10 comes from ordering by (distance + 0): adding 0 changes nothing
--    mathematically, but Postgres can no longer match it to the index, so it does an exact scan.
--
--    hnsw.ef_search = how many candidates the search keeps while walking the graph
--    (default 40). We try several values.
--
--    Expect 10/10 here even at small ef_search: with only 25,000 vectors the graph is small
--    and the greedy walk rarely goes wrong. Misses start to show at millions of vectors,
--    which is where tuning ef_search (and m / ef_construction) really matters.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION pg_temp.recall(q vector)
RETURNS integer LANGUAGE sql AS $$
  WITH exact AS (
    SELECT id FROM articles WHERE embedding IS NOT NULL
    ORDER BY (embedding <=> q) + 0 LIMIT 10       -- "+ 0": forces an exact scan
  ),
  approx AS (
    SELECT id FROM articles WHERE embedding IS NOT NULL
    ORDER BY embedding <=> q LIMIT 10             -- uses the HNSW index
  )
  SELECT count(*)::int FROM exact JOIN approx USING (id)
$$;

-- Ten different starting articles, so one lucky/unlucky query doesn't decide.
CREATE TEMP TABLE probes(title text);
INSERT INTO probes VALUES ('Volcano'), ('Bioluminescence'), ('Jazz'), ('Albert Einstein'),
  ('Apollo 11'), ('World War II'), ('Photosynthesis'), ('Football'), ('Wolfgang Amadeus Mozart'), ('Japan');

\echo '\n== 4. Average recall@10 (10 probe articles) for different hnsw.ef_search values =='
SET hnsw.ef_search = 10;
SELECT 10 AS ef_search, round(avg(pg_temp.recall(a.embedding)), 1) AS avg_recall_out_of_10
FROM probes p JOIN articles a ON a.title = p.title AND a.embedding IS NOT NULL;
SET hnsw.ef_search = 40;
SELECT 40 AS ef_search, round(avg(pg_temp.recall(a.embedding)), 1) AS avg_recall_out_of_10
FROM probes p JOIN articles a ON a.title = p.title AND a.embedding IS NOT NULL;
SET hnsw.ef_search = 100;
SELECT 100 AS ef_search, round(avg(pg_temp.recall(a.embedding)), 1) AS avg_recall_out_of_10
FROM probes p JOIN articles a ON a.title = p.title AND a.embedding IS NOT NULL;
RESET hnsw.ef_search;


-- ---------------------------------------------------------------------------
-- 5. Sizes
-- ---------------------------------------------------------------------------
\echo '\n== 5. Index sizes =='
SELECT indexrelname AS index, pg_size_pretty(pg_relation_size(indexrelid)) AS size
FROM pg_stat_user_indexes
WHERE relname = 'articles'
ORDER BY pg_relation_size(indexrelid) DESC;
