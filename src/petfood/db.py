"""Database connection and migrations.

Migrations are the numbered `.sql` files in `petfood/migrations/`. Each one runs
once, in name order, inside its own transaction, and is recorded in
`meta.schema_migration`, so running `migrate()` again only applies new files.
"""

import os
from importlib import resources

import psycopg

DEFAULT_DSN = "postgresql://petfood:petfood@localhost:5434/petfood"


def dsn() -> str:
    return os.environ.get("PETFOOD_DSN", DEFAULT_DSN)


def connect(conninfo: str | None = None) -> psycopg.Connection:
    """Autocommit connection: a plain query commits at once, and only an explicit
    `with conn.transaction():` groups writes. Without autocommit, psycopg opens a
    hidden transaction on the first query, and every later `conn.transaction()`
    becomes a mere savepoint inside it."""
    return psycopg.connect(conninfo or dsn(), autocommit=True)


def migration_files() -> list[tuple[str, str]]:
    folder = resources.files("petfood") / "migrations"
    files = sorted(p for p in folder.iterdir() if p.name.endswith(".sql"))
    return [(p.name, p.read_text(encoding="utf-8")) for p in files]


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply migrations that have not run yet. Returns the names applied."""
    with conn.transaction():
        conn.execute("CREATE SCHEMA IF NOT EXISTS meta")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta.schema_migration ("
            " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r[0] for r in conn.execute("SELECT name FROM meta.schema_migration")}
    applied = []
    for name, sql in migration_files():
        if name in done:
            continue
        with conn.transaction():
            conn.execute(sql)
            conn.execute("INSERT INTO meta.schema_migration (name) VALUES (%s)", (name,))
        applied.append(name)
    return applied
