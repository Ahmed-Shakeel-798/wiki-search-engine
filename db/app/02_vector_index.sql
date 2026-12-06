-- Production schema objects for the search app, extracted from lesson 06
-- (db/06_vector_index.sql). Used by scripts/setup.py (the packaged app) to set up a fresh database.
--
-- Unlike the lessons, this file only creates what the app needs, prints nothing and
-- is safe to run any number of times. Keep it in sync with the lesson if you change it.

-- HNSW index over the embeddings (pgvector). Build it AFTER embedding: building it first
-- and then inserting 25k vectors one by one is much slower.
SET maintenance_work_mem = '512MB';
SET max_parallel_maintenance_workers = 4;
CREATE INDEX IF NOT EXISTS articles_embedding_hnsw ON articles
  USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
RESET maintenance_work_mem;
RESET max_parallel_maintenance_workers;
