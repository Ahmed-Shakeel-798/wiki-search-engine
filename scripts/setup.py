"""Set up the database for the packaged app, from nothing to searchable.

Run by the `setup` service in docker-compose.yml (profile "app") before the API starts:
    docker compose --profile app up

Steps, each skipped when its work is already done (so this is safe to run on every start):
  1. Create the articles table              (db/schema.sql)
  2. Load the Wikipedia articles            (scripts/load.py: downloads the pinned snapshot)
  3. Embed the longest articles             (scripts/embed.py: resumes where it stopped)
  4. Build the indexes and search functions (db/app/*.sql)

The first run takes roughly 15-25 minutes on a laptop CPU, almost all of it step 3.
Later runs finish in seconds.

Optional environment variables, for a quick trial or a CI run with less data:
  SETUP_LOAD_LIMIT   load only the first N articles   (default: all 241,787)
  SETUP_EMBED_COUNT  embed the N longest articles      (default: 25,000)
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import psycopg

from settings import DATABASE_URL, ROOT

ALL_ARTICLES = 241_787  # rows in the pinned 20231101.simple snapshot
SCRIPTS = Path(__file__).resolve().parent
APP_SQL = sorted((ROOT / "db" / "app").glob("*.sql"))


def env_int(name: str, default: int | None) -> int | None:
    value = os.getenv(name, "").strip()
    if not value:
        return default
    number = int(value)
    if number < 1:
        raise SystemExit(f"{name} must be a positive number, got {value!r}")
    return number


def step(title: str):
    print(f"\n== {title} ==", flush=True)


def connect(retries: int = 30) -> psycopg.Connection:
    """Connect, retrying for a while: the database may still be starting."""
    for attempt in range(1, retries + 1):
        try:
            return psycopg.connect(DATABASE_URL, autocommit=True)
        except psycopg.OperationalError:
            if attempt == retries:
                raise
            print("Waiting for the database...", flush=True)
            time.sleep(2)


def count(conn, sql: str) -> int:
    return conn.execute(sql).fetchone()[0]


def run_script(name: str, *args: str):
    """Run one of the existing scripts exactly as you would by hand. Stops setup if it fails."""
    subprocess.run([sys.executable, str(SCRIPTS / name), *args], check=True)


def main():
    load_limit = env_int("SETUP_LOAD_LIMIT", None)
    embed_count = env_int("SETUP_EMBED_COUNT", 25_000)
    want_articles = min(load_limit or ALL_ARTICLES, ALL_ARTICLES)
    started = time.perf_counter()

    with connect() as conn:
        step("1/4 Table")
        # schema.sql uses IF NOT EXISTS, so this is a no-op on an existing database.
        conn.execute((ROOT / "db" / "schema.sql").read_text())
        print("articles table ready.")

        step("2/4 Articles")
        have = count(conn, "SELECT count(*) FROM articles")
        if have >= want_articles:
            print(f"{have:,} articles already loaded, skipping.")
        else:
            print(f"{have:,} of {want_articles:,} articles loaded: downloading and loading the rest...", flush=True)
            run_script("load.py", *(["--limit", str(load_limit)] if load_limit else []))

    # embed.py works out for itself which articles still need a vector, and does nothing
    # if they all have one. It saves after every batch, so an interrupted run resumes here.
    step("3/4 Embeddings")
    run_script("embed.py", "--limit", str(embed_count))

    with connect() as conn:
        step("4/4 Indexes and search functions")
        for path in APP_SQL:
            print(f"Applying db/app/{path.name}...", flush=True)
            conn.execute(path.read_text())

        articles = count(conn, "SELECT count(*) FROM articles")
        embedded = count(conn, "SELECT count(embedding) FROM articles")
        functions = count(conn, """
            SELECT count(DISTINCT proname) FROM pg_proc
            WHERE proname IN ('search_keyword', 'search_semantic', 'search_hybrid')""")

    if functions != 3:
        raise SystemExit(f"Setup incomplete: expected 3 search functions, found {functions}.")
    print(f"\nSetup complete in {(time.perf_counter() - started) / 60:.1f} min: "
          f"{articles:,} articles, {embedded:,} with vectors, 3 search functions.", flush=True)


if __name__ == "__main__":
    main()
