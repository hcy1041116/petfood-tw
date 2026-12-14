"""Daily pipeline steps, shared by the CLI and the Airflow DAG.

Every step is safe to run again: a snapshot that already exists is reused, a
snapshot or list run that is already loaded is skipped, and the list is fetched
incrementally from one day before the newest update already loaded.
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from petfood import (
    db,
    load_list,
    load_open,
    nutrition_store,
    open_data,
    registry_detail,
    registry_list,
    rules,
)

TAIPEI = ZoneInfo("Asia/Taipei")
SUNDAY = 6


def data_root() -> Path:
    return Path(os.environ.get("PETFOOD_DATA", "data"))


def today(now: datetime | None = None) -> str:
    return (now or datetime.now(TAIPEI)).astimezone(TAIPEI).date().isoformat()


def list_since(now: datetime, watermark: str | None) -> str | None:
    """None means a full run: the first time, and every Sunday to catch deletions."""
    if watermark is None or now.astimezone(TAIPEI).weekday() == SUNDAY:
        return None
    newest = datetime.strptime(watermark, "%Y-%m-%d %H:%M:%S")
    return (newest - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")


def fetch_open(root, date: str, *, fetch=open_data.fetch_snapshot) -> dict:
    out = Path(root) / "raw" / "open"
    folder = out / date
    if (folder / "manifest.json").exists():
        return {"snapshot": str(folder), "fetched": False}
    with open_data.make_client() as client:
        folder = fetch(client, out, date)
    return {"snapshot": str(folder), "fetched": True}


def load_open_snapshot(snapshot: str) -> dict:
    with db.connect() as conn:
        db.migrate(conn)
        r = load_open.load_snapshot(conn, snapshot)
    return r.__dict__


def fetch_list(root, now: datetime | None = None) -> dict:
    now = now or datetime.now(TAIPEI)
    with db.connect() as conn:
        db.migrate(conn)
        since = list_since(now, load_list.watermark(conn))
    mode = "full" if since is None else "incremental"
    run_id = now.astimezone(TAIPEI).strftime("%Y-%m-%dT%H%M%S") + f"-{mode}"
    with registry_list.make_client() as client:
        run = registry_list.fetch_list(client, Path(root) / "raw" / "list", run_id, since=since)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    return {"run": str(run), "mode": mode, "rows": manifest["rows"], "pages": manifest["pages"]}


def load_list_run(run: str) -> dict:
    with db.connect() as conn:
        db.migrate(conn)
        r = load_list.load_list_run(conn, run)
    return r.__dict__


def report_coverage(root, date: str) -> dict:
    with db.connect() as conn:
        c = load_list.coverage(conn)
    out = Path(root) / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"coverage-{date}.json").write_text(
        json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out / f"coverage-{date}.md").write_text(
        load_list.render_coverage(c, f"① 開放資料和 ② 申報網列表的對照（{date}）"),
        encoding="utf-8",
    )
    return {k: c[k] for k in ("both", "only_open", "only_list", "name_mismatch")}


def backfill_detail(root, limit: int) -> dict:
    """Fetch details for up to `limit` products, if inside the allowed hours."""
    with db.connect() as conn:
        db.migrate(conn)
        with registry_detail.make_client() as client:
            return registry_detail.backfill(conn, client, Path(root), limit=limit)


def parse_nutrition() -> dict:
    with db.connect() as conn:
        db.migrate(conn)
        return nutrition_store.parse_current(conn)


def run_rules(root, date: str) -> dict:
    """Run the rules, then write data/reports/rules-<date>.md."""
    with db.connect() as conn:
        db.migrate(conn)
        counts = rules.run_rules(conn)
        s = rules.summary(conn)
    out = Path(root) / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"rules-{date}.md").write_text(
        rules.render_summary(s, f"規則檢查（{date}）"), encoding="utf-8"
    )
    return counts
