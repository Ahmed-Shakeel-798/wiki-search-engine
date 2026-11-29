-- Lesson 04b: tuning the title weight for version D.
--
-- Lesson 04 showed:  combined = body_score + 2 * title_score
--   great for "find the article named X"  (Apollo 13, Volcano)
--   bad for topic searches: "jazz trumpet new orleans" -> Trumpet, Jazz, Utah Jazz...
-- The weight is a dial between those two. Here we try several values.
--
-- Candidates: instead of index B (title + body, 107 MB), we take the top 100
-- from the BODY index plus the top 100 from the TITLE index and re-rank that list.
-- Same coverage (title matches + body matches) without needing index B.
--
-- Needs indexes from lessons 03 and 04: articles_body_bm25, articles_title_bm25.
-- Run:  docker exec wiki-search-db psql -U postgres -d wiki -f /db/04b_title_weight.sql

\timing on
\pset pager off

-- Top 5 titles for query q, re-ranked with title weight w.
CREATE OR REPLACE FUNCTION pg_temp.search(q text, w numeric)
RETURNS TABLE (rank bigint, title text)
LANGUAGE sql AS $$
  WITH candidates AS MATERIALIZED (
      (SELECT id FROM articles
       ORDER BY body <@> to_bm25query(q, 'articles_body_bm25') LIMIT 100)
    UNION   -- UNION (not UNION ALL) removes articles found by both
      (SELECT id FROM articles
       ORDER BY title <@> to_bm25query(q, 'articles_title_bm25') LIMIT 100)
  ), scored AS (
    SELECT a.title,
           (a.body  <@> to_bm25query(q, 'articles_body_bm25'))
       + w * (a.title <@> to_bm25query(q, 'articles_title_bm25')) AS s
    FROM candidates c JOIN articles a USING (id)
  )
  SELECT row_number() OVER (ORDER BY s), title
  FROM (SELECT title, s FROM scored ORDER BY s LIMIT 5) x
$$;

-- One query, weights 0 / 0.5 / 1 / 2 side by side. Weight 0 = body only (version A).
CREATE OR REPLACE FUNCTION pg_temp.weights(q text)
RETURNS TABLE (rank bigint, "w=0" text, "w=0.5" text, "w=1" text, "w=2" text)
LANGUAGE sql AS $$
  SELECT rank, w0.title, w05.title, w1.title, w2.title
  FROM pg_temp.search(q, 0) w0
  FULL JOIN pg_temp.search(q, 0.5) w05 USING (rank)
  FULL JOIN pg_temp.search(q, 1)   w1  USING (rank)
  FULL JOIN pg_temp.search(q, 2)   w2  USING (rank)
  ORDER BY rank
$$;

\echo '\n== Title searches: we want the named article first =='
\echo '-- "Apollo 13"'
SELECT * FROM pg_temp.weights('Apollo 13');
\echo '-- "volcano"'
SELECT * FROM pg_temp.weights('volcano');
\echo '-- "Albert Einstein"'
SELECT * FROM pg_temp.weights('Albert Einstein');

\echo '\n== Topic searches: we want articles ABOUT the topic, not title look-alikes =='
\echo '-- "jazz trumpet new orleans"'
SELECT * FROM pg_temp.weights('jazz trumpet new orleans');
\echo '-- "volcano eruption ash aviation"'
SELECT * FROM pg_temp.weights('volcano eruption ash aviation');
\echo '-- "animals that make their own light"'
SELECT * FROM pg_temp.weights('animals that make their own light');

\echo '\nPick the smallest weight that still gets the title searches right.'
