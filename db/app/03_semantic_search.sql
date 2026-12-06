-- Production schema objects for the search app, extracted from lesson 07
-- (db/07_semantic_search.sql). Used by scripts/setup.py (the packaged app) to set up a fresh database.
--
-- Unlike the lessons, this file only creates what the app needs, prints nothing and
-- is safe to run any number of times. Keep it in sync with the lesson if you change it.

-- Semantic search: nearest vectors through the HNSW index.
CREATE OR REPLACE FUNCTION search_semantic(q vector(384), k integer DEFAULT 10)
RETURNS TABLE (id bigint, title text, url text, distance float8, similarity float8, snippet text)
LANGUAGE sql STABLE
SET hnsw.ef_search = 100
AS $$
  WITH nearest AS MATERIALIZED (
    -- The index scan: ORDER BY distance + LIMIT, with q fixed for the whole query.
    -- Only rows that have a vector (the 25k) are in the index.
    SELECT a.id, a.embedding <=> q AS distance
    FROM articles a
    WHERE a.embedding IS NOT NULL
    ORDER BY a.embedding <=> q
    LIMIT least(k, 100)
  )
  -- Fetch the text columns only for the k winners.
  SELECT a.id, a.title, a.url, n.distance, 1 - n.distance,
         left(a.body, 200) || CASE WHEN length(a.body) > 200 THEN ' …' ELSE '' END
  FROM nearest n JOIN articles a ON a.id = n.id
  ORDER BY n.distance, a.id
$$;
