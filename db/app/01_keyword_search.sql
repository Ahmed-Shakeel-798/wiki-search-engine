-- Production schema objects for the search app, extracted from lesson 05
-- (db/05_keyword_search.sql). Used by scripts/setup.py (the packaged app) to set up a fresh database.
--
-- Unlike the lessons, this file only creates what the app needs, prints nothing and
-- is safe to run any number of times. Keep it in sync with the lesson if you change it.

-- BM25 indexes on body and title (pg_textsearch). IF NOT EXISTS: a no-op once built.
SET maintenance_work_mem = '256MB';
SET max_parallel_maintenance_workers = 4;
CREATE INDEX IF NOT EXISTS articles_body_bm25  ON articles USING bm25 (body)  WITH (text_config = 'english');
CREATE INDEX IF NOT EXISTS articles_title_bm25 ON articles USING bm25 (title) WITH (text_config = 'english');
RESET maintenance_work_mem;
RESET max_parallel_maintenance_workers;

-- Keyword search: top `pool` candidates from each index, ranked by body + title_weight * title.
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
