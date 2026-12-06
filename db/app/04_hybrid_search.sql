-- Production schema objects for the search app, extracted from lesson 08
-- (db/08_hybrid_search.sql). Used by scripts/setup.py (the packaged app) to set up a fresh database.
--
-- Unlike the lessons, this file only creates what the app needs, prints nothing and
-- is safe to run any number of times. Keep it in sync with the lesson if you change it.

-- An older version had a different parameter list; drop it so only the current one exists.
DROP FUNCTION IF EXISTS search_hybrid(text, vector, integer, integer, integer);

-- Hybrid search: weighted Reciprocal Rank Fusion of search_keyword and search_semantic.
CREATE OR REPLACE FUNCTION search_hybrid(
    q          text,
    qv         vector(384),
    k          integer DEFAULT 10,
    pool       integer DEFAULT 20,
    rrf_k      integer DEFAULT 10,
    kw_weight  float8  DEFAULT 1.0,
    sem_weight float8  DEFAULT 1.0
)
RETURNS TABLE (id bigint, title text, url text, rrf float8,
               keyword_rank bigint, semantic_rank bigint, snippet text)
LANGUAGE sql STABLE
AS $$
  WITH kw AS MATERIALIZED (
    -- search_keyword already returns its results best-first; row_number numbers them 1, 2, 3...
    SELECT s.id, s.title, s.url, s.snippet,
           row_number() OVER (ORDER BY s.score, s.id) AS r
    FROM search_keyword(q, pool) s
  ),
  sem AS MATERIALIZED (
    SELECT s.id, s.title, s.url, s.snippet,
           row_number() OVER (ORDER BY s.distance, s.id) AS r
    FROM search_semantic(qv, pool) s
  ),
  fused AS (
    -- FULL JOIN keeps articles found by only one method (the other side is NULL).
    SELECT coalesce(kw.id, sem.id)       AS id,
           coalesce(kw.title, sem.title) AS title,
           coalesce(kw.url, sem.url)     AS url,
           coalesce(kw_weight / (rrf_k + kw.r), 0)
             + coalesce(sem_weight / (rrf_k + sem.r), 0) AS rrf,
           kw.r  AS keyword_rank,
           sem.r AS semantic_rank,
           coalesce(kw.snippet, sem.snippet) AS snippet
    FROM kw FULL JOIN sem ON kw.id = sem.id
  )
  SELECT id, title, url, rrf, keyword_rank, semantic_rank, snippet
  FROM fused
  ORDER BY rrf DESC, id
  LIMIT k
$$;
