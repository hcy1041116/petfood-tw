"""Load a snapshot of source ① into PostgreSQL and keep product history (SCD Type 2).

Each load compares the snapshot with the current versions in
`core.product_version`:

- same hash      -> unchanged, nothing written
- different hash -> close the current version (valid_to = snapshot date), add a new one
- missing        -> close the current version, add nothing (the product disappeared)
- new food_id    -> add a version

Snapshots must be loaded in date order; loading one again is a no-op.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from petfood.profile import load_rows


class LoadError(RuntimeError):
    pass


@dataclass
class LoadResult:
    snapshot_date: str
    status: str  # "loaded" or "already_loaded"
    row_count: int = 0
    added: int = 0
    changed: int = 0
    removed: int = 0
    unchanged: int = 0


def record_hash(record: dict) -> str:
    """Same content -> same hash, whatever the key order."""
    canonical = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_snapshot(conn: psycopg.Connection, snapshot_dir) -> LoadResult:
    snapshot_dir = Path(snapshot_dir)
    manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    date = manifest["snapshot_date"]

    loaded = conn.execute(
        "SELECT 1 FROM raw.open_snapshot WHERE snapshot_date = %s", (date,)
    ).fetchone()
    if loaded:
        return LoadResult(date, "already_loaded")
    latest = conn.execute("SELECT max(snapshot_date)::text FROM raw.open_snapshot").fetchone()[0]
    if latest and date < latest:
        raise LoadError(f"snapshot {date} is older than the latest loaded one ({latest})")

    rows = load_rows(snapshot_dir)
    if len(rows) != manifest["total_rows"]:
        raise LoadError(
            f"{snapshot_dir} has {len(rows)} rows but its manifest says {manifest['total_rows']}"
        )
    ids = [r["ID"] for r in rows]
    if len(set(ids)) != len(ids):
        raise LoadError(f"{snapshot_dir} has duplicate food ids")

    with conn.transaction():
        conn.execute("TRUNCATE staging.open_product")
        with conn.cursor().copy(
            "COPY staging.open_product (food_id, record, record_hash) FROM STDIN"
        ) as copy:
            for r in rows:
                copy.write_row((r["ID"], json.dumps(r, ensure_ascii=False), record_hash(r)))

        changed = conn.execute(
            """
            UPDATE core.product_version v
               SET valid_to = %(d)s, is_current = false
              FROM staging.open_product s
             WHERE v.is_current AND s.food_id = v.food_id AND s.record_hash <> v.record_hash
            """,
            {"d": date},
        ).rowcount
        removed = conn.execute(
            """
            UPDATE core.product_version v
               SET valid_to = %(d)s, is_current = false
             WHERE v.is_current
               AND NOT EXISTS (SELECT 1 FROM staging.open_product s WHERE s.food_id = v.food_id)
            """,
            {"d": date},
        ).rowcount
        inserted = conn.execute(
            """
            INSERT INTO core.product_version (food_id, record, record_hash, valid_from)
            SELECT s.food_id, s.record, s.record_hash, %(d)s
              FROM staging.open_product s
             WHERE NOT EXISTS (
                   SELECT 1 FROM core.product_version v
                    WHERE v.food_id = s.food_id AND v.is_current)
            """,
            {"d": date},
        ).rowcount

        result = LoadResult(
            snapshot_date=date,
            status="loaded",
            row_count=len(rows),
            added=inserted - changed,
            changed=changed,
            removed=removed,
            unchanged=len(rows) - inserted,
        )
        conn.execute(
            """
            INSERT INTO raw.open_snapshot
                (snapshot_date, manifest, row_count, added, changed, removed, unchanged)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                date,
                Jsonb(manifest),
                result.row_count,
                result.added,
                result.changed,
                result.removed,
                result.unchanged,
            ),
        )
    return result
