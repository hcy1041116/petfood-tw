"""Load source ② runs into PostgreSQL, and compare coverage with source ①."""

import html
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from petfood.registry_list import parse_list_page

SAMPLE = 10


@dataclass
class ListLoadResult:
    run_id: str
    status: str  # "loaded" or "already_loaded"
    rows: int = 0
    upserted: int = 0


def _clean(value) -> str | None:
    if value is None:
        return None
    return html.unescape(str(value)).strip()


def _run_rows(run_dir: Path) -> list[dict]:
    """Rows of every page, one per food_id (the newest UpdateDate wins)."""
    newest: dict[str, dict] = {}
    for path in sorted(run_dir.glob("page-*.json")):
        rows, _ = parse_list_page(path.read_bytes())
        for r in rows:
            seen = newest.get(r["FoodID"])
            if seen is None or r["UpdateDate"] > seen["UpdateDate"]:
                newest[r["FoodID"]] = r
    return list(newest.values())


def load_list_run(conn: psycopg.Connection, run_dir) -> ListLoadResult:
    run_dir = Path(run_dir)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    run_id = manifest["run_id"]
    if conn.execute("SELECT 1 FROM raw.list_run WHERE run_id = %s", (run_id,)).fetchone():
        return ListLoadResult(run_id, "already_loaded")

    rows = _run_rows(run_dir)
    full_run_id = run_id if manifest.get("mode") == "full" else None
    with conn.transaction():
        upserted = 0
        with conn.cursor() as cur:
            for r in rows:
                cur.execute(
                    """
                    INSERT INTO core.registry_listing AS t
                        (food_id, food_name, company_id, company_name, company_type,
                         open_flag, item_type, source_type, food_status, updated_at, record,
                         first_run_id, last_run_id, last_full_run_id)
                    VALUES (%(food_id)s, %(food_name)s, %(company_id)s, %(company_name)s,
                            %(company_type)s, %(open_flag)s, %(item_type)s, %(source_type)s,
                            %(food_status)s, (%(updated)s || '+08')::timestamptz, %(record)s,
                            %(run_id)s, %(run_id)s, %(full)s)
                    ON CONFLICT (food_id) DO UPDATE SET
                        food_name = excluded.food_name,
                        company_id = excluded.company_id,
                        company_name = excluded.company_name,
                        company_type = excluded.company_type,
                        open_flag = excluded.open_flag,
                        item_type = excluded.item_type,
                        source_type = excluded.source_type,
                        food_status = excluded.food_status,
                        updated_at = excluded.updated_at,
                        record = excluded.record,
                        last_run_id = excluded.last_run_id,
                        last_full_run_id = coalesce(excluded.last_full_run_id, t.last_full_run_id)
                    WHERE excluded.updated_at >= t.updated_at
                    """,
                    {
                        "food_id": r["FoodID"],
                        "food_name": _clean(r.get("FoodName")),
                        "company_id": _clean(r.get("Companyid")),
                        "company_name": _clean(r.get("CompanyName")),
                        "company_type": _clean(r.get("CompanyTypeName")),
                        "open_flag": _clean(r.get("OpenFlag")),
                        "item_type": _clean(r.get("ItemType")),
                        "source_type": _clean(r.get("SourceType")),
                        "food_status": _clean(r.get("FoodStatus")),
                        "updated": r["UpdateDate"],
                        "record": Jsonb(r),
                        "run_id": run_id,
                        "full": full_run_id,
                    },
                )
                upserted += cur.rowcount
        if full_run_id:
            # a full run saw every listing, so mark the ones it saw even if unchanged
            conn.execute(
                "UPDATE core.registry_listing SET last_full_run_id = %s WHERE food_id = ANY(%s)",
                (run_id, [r["FoodID"] for r in rows]),
            )
        conn.execute(
            "INSERT INTO raw.list_run (run_id, manifest, rows, upserted) VALUES (%s, %s, %s, %s)",
            (run_id, Jsonb(manifest), len(rows), upserted),
        )
    return ListLoadResult(run_id, "loaded", len(rows), upserted)


def watermark(conn: psycopg.Connection) -> str | None:
    """Newest registry update time loaded so far, in the site's format (Taipei time)."""
    return conn.execute(
        "SELECT to_char(max(updated_at) AT TIME ZONE 'Asia/Taipei', 'YYYY-MM-DD HH24:MI:SS')"
        " FROM core.registry_listing"
    ).fetchone()[0]


def normalize_name(name: str | None) -> str:
    """A name compared loosely: full-width to half-width (NFKC), HTML entities undone
    (the open data has '＆amp', '＆lt', '＆#39'...), whitespace runs to one space."""
    text = html.unescape(unicodedata.normalize("NFKC", name or ""))
    return re.sub(r"\s+", " ", text).strip()


def coverage(conn: psycopg.Connection) -> dict:
    """How sources ① and ② line up, by food_id."""
    q = conn.execute
    both, only_open, only_list = q(
        """
        SELECT count(*) FILTER (WHERE p.food_id IS NOT NULL AND r.food_id IS NOT NULL),
               count(*) FILTER (WHERE r.food_id IS NULL),
               count(*) FILTER (WHERE p.food_id IS NULL)
        FROM core.product p FULL JOIN core.registry_listing r USING (food_id)
        """
    ).fetchone()
    only_open_sample = [
        r[0]
        for r in q(
            "SELECT p.food_id FROM core.product p LEFT JOIN core.registry_listing r USING (food_id)"
            " WHERE r.food_id IS NULL ORDER BY p.food_id DESC LIMIT %s",
            (SAMPLE,),
        )
    ]
    only_list_sample = [
        r[0]
        for r in q(
            "SELECT r.food_id FROM core.registry_listing r LEFT JOIN core.product p USING (food_id)"
            " WHERE p.food_id IS NULL ORDER BY r.food_id DESC LIMIT %s",
            (SAMPLE,),
        )
    ]
    only_open_by_item = dict(
        q(
            "SELECT coalesce(nullif(p.item_type, ''), '(空白)'), count(*) FROM core.product p"
            " LEFT JOIN core.registry_listing r USING (food_id) WHERE r.food_id IS NULL"
            " GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
    )
    only_open_by_year = dict(
        q(
            "SELECT substr(p.food_id, 2, 4), count(*) FROM core.product p"
            " LEFT JOIN core.registry_listing r USING (food_id) WHERE r.food_id IS NULL"
            " GROUP BY 1 ORDER BY 1"
        ).fetchall()
    )
    pairs = q(
        "SELECT p.name, r.food_name FROM core.product p JOIN core.registry_listing r USING (food_id)"
    ).fetchall()
    name_mismatch_raw = sum(a != b for a, b in pairs)
    name_mismatch = sum(normalize_name(a) != normalize_name(b) for a, b in pairs)
    open_flag_in_both = dict(
        q(
            "SELECT r.open_flag, count(*) FROM core.product p JOIN core.registry_listing r"
            " USING (food_id) GROUP BY 1 ORDER BY 1"
        ).fetchall()
    )
    return {
        "both": both,
        "only_open": only_open,
        "only_list": only_list,
        "only_open_sample": only_open_sample,
        "only_list_sample": only_list_sample,
        "only_open_by_item": only_open_by_item,
        "only_open_by_year": only_open_by_year,
        "name_mismatch": name_mismatch,
        "name_mismatch_raw": name_mismatch_raw,
        "open_flag_in_both": open_flag_in_both,
    }


def render_coverage(c: dict, title: str) -> str:
    lines = [
        f"# {title}",
        "",
        f"- 兩邊都有：{c['both']:,}",
        f"- 只在 ① 開放資料：{c['only_open']:,}　例：{c['only_open_sample']}",
        f"- 只在 ② 申報網列表：{c['only_list']:,}　例：{c['only_list_sample']}",
        (
            f"- 兩邊都有但品名不同：{c['name_mismatch']:,}"
            f"（全形半形、HTML 編碼、空白都統一後；原文不同的有 {c['name_mismatch_raw']:,}）"
        ),
        f"- 兩邊都有的上架狀態：{c['open_flag_in_both']}",
        "",
        "## 只在 ① 的商品，依種類",
        "",
        "| 種類 | 筆數 |",
        "|---|---:|",
        *[f"| {k} | {v:,} |" for k, v in c["only_open_by_item"].items()],
        "",
        "## 只在 ① 的商品，依編號年份",
        "",
        "| 年份 | 筆數 |",
        "|---|---:|",
        *[f"| {k} | {v:,} |" for k, v in c["only_open_by_year"].items()],
    ]
    return "\n".join(lines) + "\n"
