import json
import os

import psycopg
import pytest

from petfood.db import migrate

TEST_DSN = os.environ.get(
    "PETFOOD_TEST_DSN", "postgresql://petfood:petfood@localhost:5434/petfood_test"
)
SCHEMAS = "raw, staging, core, meta, review"


@pytest.fixture
def conn():
    """A migrated, empty test database. Fails loudly when the database is not running."""
    try:
        c = psycopg.connect(TEST_DSN, autocommit=True)  # same as petfood.db.connect
    except psycopg.OperationalError as exc:
        pytest.fail(f"test database not reachable; start it with `docker compose up -d db`: {exc}")
    c.execute(f"DROP SCHEMA IF EXISTS {SCHEMAS} CASCADE")
    migrate(c)
    yield c
    c.close()


def write_snapshot(root, date, rows):
    """A snapshot folder shaped like the ones `fetch_snapshot` writes."""
    folder = root / date
    folder.mkdir(parents=True)
    (folder / "page-00.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    manifest = {"snapshot_date": date, "pages": 1, "total_rows": len(rows)}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder
