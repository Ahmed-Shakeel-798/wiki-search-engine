-- Lesson 07: the final semantic search function.
--
-- Needs: embeddings (scripts/embed.py) and the HNSW index (lesson 06).
-- Run:   docker exec wiki-search-db psql -U postgres -d wiki -f /db/07_semantic_search.sql
--
-- Division of labour:
--   Python  turns the user's text into a query vector (Postgres can't run the model).
--   Postgres finds the stored vectors closest to it, using the HNSW index.
-- scripts/search.py does the Python half and calls this function.

\timing on
\pset pager off

-- ---------------------------------------------------------------------------
-- 1. The function
--
--    q      the query vector (384 numbers, from the same model as the articles)
--    k      how many results
--
--    Returns distance (0 = same direction, smaller = closer) and also
--    similarity = 1 - distance, which is easier to read (1 = same meaning).
--
--    SET hnsw.ef_search = 100:
--      HNSW keeps at most ef_search candidates while walking the graph, so it can
--      never return MORE than ef_search rows. With the default (40), asking for
--      k = 50 would silently give you 40. 100 covers any k we'll use, and from
--      lesson 06 we know the extra accuracy costs almost nothing at 25k vectors.
--      The SET applies only while this function runs.
--
--    Snippet: semantic search has no "matched words" to highlight, so we return the
--    start of the body: the same text the article's vector was made from.
-- ---------------------------------------------------------------------------
\echo '\n== 1. Creating search_semantic() =='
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


-- ---------------------------------------------------------------------------
-- 2. Try it without Python: use an article's own vector as the query
--    ("articles most similar to Bioluminescence").
-- ---------------------------------------------------------------------------
\echo '\n== 2. search_semantic(<Bioluminescence''s vector>, 5) =='
SELECT title, round(similarity::numeric, 3) AS similarity
FROM search_semantic((SELECT embedding FROM articles WHERE title = 'Bioluminescence'), 5);

\echo '\n== 3. Asking for more than the default ef_search (40) still works =='
SELECT count(*) AS results
FROM search_semantic((SELECT embedding FROM articles WHERE title = 'Bioluminescence'), 60);

\echo '\nNow search with real text:  python scripts/search.py "animals that make their own light"'
