-- Lesson 05: the final keyword search.
--
-- Decision from lesson 04b:
--   candidates = top 100 by body BM25  UNION  top 100 by title BM25
--   score      = body_score + 0.5 * title_score     (lower = better)
--
-- This lesson:
--   1. drops the indexes we no longer need,
--   2. stores the search as a function, search_keyword(), that the FastAPI backend will call,
--   3. adds a highlighted snippet so users can see WHY a result matched.
--
-- Run:  docker exec wiki-search-db psql -U postgres -d wiki -f /db/05_keyword_search.sql

\timing on
\pset pager off

-- ---------------------------------------------------------------------------
-- 1. Indexes: keep two, drop three
-- ---------------------------------------------------------------------------
\echo '\n== 1. Dropping indexes we no longer need =='
DROP INDEX IF EXISTS articles_body_gin;          -- lesson 02 comparison only
DROP INDEX IF EXISTS articles_title_body_bm25;   -- version B: replaced by body + title candidates
DROP INDEX IF EXISTS articles_title3_body_bm25;  -- version C: didn't help

-- The two we keep (already built in lessons 03 and 04; these are no-ops then).
SET maintenance_work_mem = '256MB';
SET max_parallel_maintenance_workers = 4;
CREATE INDEX IF NOT EXISTS articles_body_bm25  ON articles USING bm25 (body)  WITH (text_config = 'english');
CREATE INDEX IF NOT EXISTS articles_title_bm25 ON articles USING bm25 (title) WITH (text_config = 'english');


-- ---------------------------------------------------------------------------
-- 2. The search function
--
--    Unlike the pg_temp helpers in lesson 04, this one is permanent: it lives in
--    the database like a table does, so any client (psql, FastAPI) can call it.
--
--    Parameters (with defaults, so search_keyword('volcano') just works):
--      q             the user's search text
--      k             how many results to return
--      title_weight  the dial from lesson 04b
--      pool          candidates taken from EACH index before re-ranking
--
--    Snippets: ts_headline finds the passages of the body containing the query
--    words and wraps each match in [[ ]]. We use plain markers instead of HTML
--    tags on purpose: article text is untrusted, so the frontend will escape it
--    first and only then turn [[ ]] into highlighting.
--    plainto_tsquery joins words with & (AND); swapping & for | (OR) highlights
--    every query word that appears, even if some words are missing.
-- ---------------------------------------------------------------------------
\echo '\n== 2. Creating search_keyword() =='
CREATE OR REPLACE FUNCTION search_keyword(
    q            text,
    k            integer DEFAULT 10,
    title_weight float8  DEFAULT 0.5,
    pool         integer DEFAULT 100
)
RETURNS TABLE (id bigint, title text, url text, score float8, snippet text)
LANGUAGE sql STABLE
AS $$
  WITH candidates AS MATERIALIZED (
      (SELECT a.id FROM articles a
       WHERE btrim(q) <> ''
       ORDER BY a.body <@> to_bm25query(q, 'articles_body_bm25') LIMIT pool)
    UNION
      (SELECT a.id FROM articles a
       WHERE btrim(q) <> ''
       ORDER BY a.title <@> to_bm25query(q, 'articles_title_bm25') LIMIT pool)
  ),
  scored AS MATERIALIZED (
    SELECT a.id,
           (a.body <@> to_bm25query(q, 'articles_body_bm25'))
             + title_weight * (a.title <@> to_bm25query(q, 'articles_title_bm25')) AS score
    FROM candidates c JOIN articles a ON a.id = c.id
  ),
  top AS MATERIALIZED (
    SELECT s.id, s.score FROM scored s
    WHERE s.score < 0          -- 0 means no query word matched at all
    ORDER BY s.score, s.id     -- id breaks ties so results are always in the same order
    LIMIT k
  )
  -- Snippets are slow-ish (they re-read the body), so only build them for the final k rows.
  SELECT a.id, a.title, a.url, t.score,
         ts_headline('english', a.body,
                     replace(plainto_tsquery('english', q)::text, '&', '|')::tsquery,
                     'StartSel=[[, StopSel=]], MaxWords=35, MinWords=15, MaxFragments=2, FragmentDelimiter=" … "')
  FROM top t JOIN articles a ON a.id = t.id
  ORDER BY t.score, a.id
$$;


-- ---------------------------------------------------------------------------
-- 3. Try it
-- ---------------------------------------------------------------------------
\echo '\n== 3a. search_keyword(''Apollo 13'', 5) =='
SELECT title, round(score::numeric, 2) AS score, snippet
FROM search_keyword('Apollo 13', 5);

\echo '\n== 3b. search_keyword(''jazz trumpet new orleans'', 5) =='
SELECT title, round(score::numeric, 2) AS score, snippet
FROM search_keyword('jazz trumpet new orleans', 5);

\echo '\n== 3c. A word that appears nowhere returns nothing (not random rows) =='
SELECT count(*) AS results FROM search_keyword('qwxzvbnm');

\echo '\n== 3d. An empty query returns nothing =='
SELECT count(*) AS results FROM search_keyword('   ');

\echo '\n== 3e. The dial still works: title_weight => 0 gives body-only ranking =='
SELECT title FROM search_keyword('Apollo 13', 5, title_weight => 0);


-- ---------------------------------------------------------------------------
-- 4. What's left on disk
-- ---------------------------------------------------------------------------
\echo '\n== 4. Remaining indexes =='
SELECT indexrelname AS index, pg_size_pretty(pg_relation_size(indexrelid)) AS size
FROM pg_stat_user_indexes
WHERE relname = 'articles'
ORDER BY pg_relation_size(indexrelid) DESC;
