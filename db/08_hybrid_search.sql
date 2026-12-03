-- Lesson 08: hybrid search with Reciprocal Rank Fusion (RRF).
--
-- Needs: search_keyword() (lesson 05) and search_semantic() (lesson 07).
-- Run:   docker exec wiki-search-db psql -U postgres -d wiki -f /db/08_hybrid_search.sql
--
-- Keyword and semantic search fail in opposite places (lesson 07):
--   keyword:  great at names/numbers ("Apollo 13"), blind to meaning ("Animator" for light)
--   semantic: great at meaning ("Bioluminescence"), fuzzy on exact names, only 25k articles
-- Hybrid search runs both and merges the two ranked lists.

\timing on
\pset pager off

-- ---------------------------------------------------------------------------
-- 1. RRF by hand, on made-up ranks
--
--    rrf = 1/(60 + keyword_rank) + 1/(60 + semantic_rank)
--    A list the article is missing from adds 0.
--
--    Why ranks and not scores? BM25 scores (-24, -17...) and similarities (0.5, 0.4...)
--    are on different scales: you can't add them. Ranks are always comparable.
--    The 60 (called k in the RRF paper) damps the top: rank 1 vs rank 2 is 1/61 vs 1/62,
--    a small difference, so one list can't dominate just by having a confident #1.
--    60 is the paper's default. Our function ends up using 10; section 4 shows why.
-- ---------------------------------------------------------------------------
\echo '\n== 1. RRF on made-up ranks =='
SELECT article, keyword_rank, semantic_rank,
       round(coalesce(1.0 / (60 + keyword_rank), 0)
           + coalesce(1.0 / (60 + semantic_rank), 0), 4) AS rrf
FROM (VALUES
  ('A: #1 in keyword only',        1,    NULL),
  ('B: #1 in semantic only',       NULL, 1),
  ('C: #5 in both',                5,    5),
  ('D: #2 keyword, #20 semantic',  2,    20)
) AS t(article, keyword_rank, semantic_rank)
ORDER BY rrf DESC;
-- C and D win: being found by BOTH methods beats being #1 in just one.
-- That's usually good (agreement is a strong sign), but see section 4 for the catch.


-- ---------------------------------------------------------------------------
-- 2. The function
--
--    q           the query text      (for keyword search)
--    qv          the query vector    (for semantic search: same query, embedded in Python)
--    k           how many results
--    pool        candidates taken from EACH method before fusing
--    rrf_k       the constant in 1/(rrf_k + rank)
--    kw_weight   how much the keyword list counts      (the course repo's slider)
--    sem_weight  how much the semantic list counts
--
--    Defaults pool = 20 and rrf_k = 10 were picked by measuring, not by the book:
--    see section 4. Equal weights = plain RRF.
--
--    Returns both ranks too, so you can see WHY an article ended up where it did
--    (NULL = that method didn't find it in its top `pool`).
--
--    Snippet: the keyword snippet if keyword search found the article (it highlights
--    the matched words), otherwise the semantic one (the start of the article).
-- ---------------------------------------------------------------------------
\echo '\n== 2. Creating search_hybrid() =='
-- CREATE OR REPLACE can't change a function's parameter list (it would create a second
-- function with the same name instead), so drop any earlier version first.
DROP FUNCTION IF EXISTS search_hybrid(text, vector, integer, integer, integer);
DROP FUNCTION IF EXISTS search_hybrid(text, vector, integer, integer, integer, float8, float8);
CREATE FUNCTION search_hybrid(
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


-- ---------------------------------------------------------------------------
-- 3. Quick check without Python. We don't have a real query vector in SQL, so we
--    borrow the Volcano article's vector as a stand-in for the query "volcano".
--    For real queries use:  python scripts/search.py "your query" --mode hybrid
-- ---------------------------------------------------------------------------
\echo '\n== 3. search_hybrid(''volcano'', <Volcano article''s vector>, 8) =='
SELECT title, round(rrf::numeric, 4) AS rrf, keyword_rank, semantic_rank
FROM search_hybrid('volcano', (SELECT embedding FROM articles WHERE title = 'Volcano'), 8);


-- ---------------------------------------------------------------------------
-- 4. Why pool = 20 and rrf_k = 10 (measured on the real data)
--
--    With the textbook settings (pool 50, rrf_k 60), "weak agreement" wins too often:
--    an article at keyword #45 + semantic #25 scores 1/105 + 1/85 = 0.021, beating
--    keyword's confident #1 that semantic can't see (1/61 = 0.016).
--    That bites us especially hard because 216k of 241k articles have NO vector:
--    "semantic didn't find it" often just means "semantic couldn't see it".
--
--    Expected article's position for six test queries (lower is better):
--
--      rrf_k pool | Bioluminescence  Louis Armstrong  Apollo 13  Volcano  Einstein  "mountain that explodes"
--         60   50 |      #13               #8            #4        #1       #1          #12
--         60   20 |      #10               #5            #4        #1       #1          #12
--         10   20 |      #10               #4            #2        #1       #1          #12
--
--    Smaller pool: fewer deep, weak candidates to "agree" by accident.
--    Smaller rrf_k: a #1 counts clearly more than a #20 (1/11 vs 1/30, instead of 1/61 vs 1/80).
--
--    What no setting fixes: an article ranked mid-list by only ONE method
--    (Bioluminescence: semantic #4, keyword none) loses to articles both methods half-like.
--    That's RRF's nature. The weights are the dial for leaning one way.
-- ---------------------------------------------------------------------------
\echo '\n== 4. Same query, leaning on semantic (kw_weight 0.5, sem_weight 1.5) =='
SELECT title, round(rrf::numeric, 4) AS rrf, keyword_rank, semantic_rank
FROM search_hybrid('volcano', (SELECT embedding FROM articles WHERE title = 'Volcano'), 8,
                   kw_weight => 0.5, sem_weight => 1.5);
