"""Backfill source ③ (the registry's detail API): English name, makers, photos.

Every response carries the package photo as base64, so this is the heaviest
source. Following ADR 0001 it runs slowly in the background:

- only off-peak, to keep the load low: weeknights 19:00-08:00 and weekends (Asia/Taipei)
- one request at a time, `pause` seconds apart, honest User-Agent
- resumable: `core.detail_fetch` records every product asked for, including
  one that could not be stored ('error', with the reason), so a single bad
  record never blocks the queue
- stops after `max_failures` failed products in a row, or when free disk space
  drops below `min_free_bytes`

Photos are decoded into files; the raw JSON is kept without the base64 text.
"""

import base64
import binascii
import hashlib
import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import psycopg
from psycopg.types.json import Jsonb

from petfood.http import FetchError, send_with_retry
from petfood.registry_list import HEADERS, URL

TAIPEI = ZoneInfo("Asia/Taipei")
PAUSE_S = 3.0
TIMEOUT_S = 120.0
MIN_FREE_BYTES = 30e9  # photos may total 35-90 GB; stop well before the disk fills
BARCODE = re.compile(r"^\d{8}$|^\d{12,14}$")


def make_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_S)


def in_window(now: datetime) -> bool:
    """Weeknights 19:00-08:00 and all weekend, Taipei time."""
    t = now.astimezone(TAIPEI)
    return t.weekday() >= 5 or t.hour >= 19 or t.hour < 8


def detail_body(food_id: str) -> dict:
    return {"Method": "FoodData", "Param": {"action": "getFoodDataDetail", "FoodID": food_id}}


def parse_detail(body: bytes) -> dict | None:
    """The decoded Message, or None when the registry has no such product."""
    try:
        outer = json.loads(body)
    except json.JSONDecodeError as exc:
        raise FetchError(f"detail is not valid JSON: {exc}") from exc
    if not isinstance(outer, dict):
        raise FetchError(f"detail is not a JSON object: {body[:200]!r}")
    if outer.get("Success") is not True:
        return None
    message = json.loads(outer["Message"])
    if not message.get("_FoodDetail"):
        return None
    return message


def candidates(conn: psycopg.Connection, limit: int) -> list[str]:
    """Products not asked for yet: listed ones first, then newest food ids."""
    rows = conn.execute(
        """
        SELECT p.food_id
          FROM core.product p
          LEFT JOIN core.detail_fetch d USING (food_id)
          LEFT JOIN core.registry_listing r USING (food_id)
         WHERE d.food_id IS NULL
         ORDER BY (r.open_flag = '上架') DESC NULLS LAST, p.food_id DESC
         LIMIT %s
        """,
        (limit,),
    ).fetchall()
    return [r[0] for r in rows]


def _ext(file_ext: str | None) -> str:
    ext = re.sub(r"[^a-z0-9]", "", (file_ext or "").lower())
    return ext or "bin"


def _barcode(detail: dict) -> str | None:
    for value in (detail.get("Barcode"), detail.get("CFoodID")):
        v = (value or "").strip()
        if BARCODE.match(v):
            return v
    return None


# The registry turns its DataSet tables into JSON keys by plain text replacement
# (Table -> _FoodDetail, Table1 -> _Nutrient, ...). The replacement also hits
# those words inside a photo's base64, so undo it. Found 2026-12-16 on
# F202611100018: undoing "_FoodDetail" gave exactly FileSize bytes and a PNG whose
# 52 chunk CRCs all check out.
SERVER_RENAMES = {
    "_FoodDetail": "Table",
    "_Nutrient": "Table1",
    "_Oems": "Table2",
    "_Files": "Table3",
    "FoodDataUnits": "Table4",
}


def decode_photo(b64: str, file_size: int | None) -> tuple[bytes, bool]:
    """(bytes, repaired).

    Clean base64 of the right size is used as is. Otherwise undo the server's
    renames and use that only if it gives exactly file_size bytes. Clean base64
    of another size is still a whole image (the registry's FileSize can be off,
    e.g. F202612040001 is a complete JPEG 38 KB larger), so it is kept.
    """
    try:
        direct = base64.b64decode(b64, validate=True)
    except binascii.Error as exc:
        direct, direct_error = None, exc
    if direct is not None and (not file_size or len(direct) == file_size):
        return direct, False
    fixed = b64
    for renamed, original in SERVER_RENAMES.items():
        fixed = fixed.replace(renamed, original)
    if fixed != b64:
        try:
            repaired = base64.b64decode(fixed, validate=True)
            if not file_size or len(repaired) == file_size:
                return repaired, True
        except binascii.Error:
            pass
    if direct is not None:
        return direct, False
    raise ValueError(f"invalid base64: {direct_error}")


def save_files(root: Path, food_id: str, message: dict) -> tuple[str, list[dict]]:
    """Write photos and the raw JSON (base64 replaced by path and hash)."""
    shard = food_id[:7]
    photos = []
    files = []
    for seq, f in enumerate(message.get("_Files") or [], start=1):
        kept = {k: v for k, v in f.items() if k != "FileBase64string"}
        try:
            data, repaired = decode_photo(f.get("FileBase64string") or "", f.get("FileSize"))
        except ValueError as exc:
            # a photo we cannot decode: keep the product without it
            files.append({**kept, "seq": seq, "error": str(exc)})
            continue
        ext = _ext(f.get("FileExt"))
        rel = Path("photos") / shard / f"{food_id}-{seq}.{ext}"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
        photo = {
            "seq": seq,
            "file_name": f.get("FileName"),
            "ext": ext,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "path": str(rel),
        }
        photos.append(photo)
        files.append(
            {
                **kept,
                "path": photo["path"],
                "sha256": photo["sha256"],
                "repaired": repaired,
                "size_matches_registry": not f.get("FileSize") or len(data) == int(f["FileSize"]),
            }
        )
    raw = {**message, "_Files": files}
    raw_rel = Path("raw") / "detail" / shard / f"{food_id}.json"
    (root / raw_rel).parent.mkdir(parents=True, exist_ok=True)
    (root / raw_rel).write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    return str(raw_rel), photos


def store(conn, food_id, message, raw_path, photos, response_bytes) -> None:
    d = message["_FoodDetail"][0]
    updated = d.get("UpdateDate1")
    conn.execute(
        "INSERT INTO core.detail_fetch (food_id, status, response_bytes, raw_path)"
        " VALUES (%s, 'ok', %s, %s)",
        (food_id, response_bytes, raw_path),
    )
    conn.execute(
        """
        INSERT INTO core.product_detail
            (food_id, english_name, barcode, cfood_id, nutrient_type, nutrient_table, units,
             origin_country, open_flag, registry_updated_at, record)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, (%s || '+08')::timestamptz, %s)
        """,
        (
            food_id,
            (d.get("FoodEName") or "").strip() or None,
            _barcode(d),
            d.get("CFoodID"),
            (d.get("NutrientType") or "").strip() or None,
            Jsonb(message.get("_Nutrient") or []),
            Jsonb(message.get("FoodDataUnits") or []),
            (d.get("OriginCountry") or "").strip() or None,
            (d.get("OpenFlag") or "").strip() or None,
            updated,
            Jsonb(d),
        ),
    )
    for seq, m in enumerate(message.get("_Oems") or [], start=1):
        conn.execute(
            "INSERT INTO core.product_maker (food_id, seq, oem_id, oem_name, step_id, step_name)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (
                food_id,
                seq,
                m.get("OemID"),
                (m.get("OemName") or "").strip() or None,
                (m.get("StepID") or "").strip() or None,
                m.get("StepName"),
            ),
        )
    for p in photos:
        conn.execute(
            "INSERT INTO core.product_photo (food_id, seq, file_name, ext, bytes, sha256, path)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (food_id, p["seq"], p["file_name"], p["ext"], p["bytes"], p["sha256"], p["path"]),
        )


def forget(conn: psycopg.Connection, ids: list[str]) -> None:
    """Remove stored detail for `ids`, so they can be fetched again."""
    with conn.transaction():
        for table in ("product_photo", "product_maker", "product_detail", "detail_fetch"):
            conn.execute(f"DELETE FROM core.{table} WHERE food_id = ANY(%s)", (ids,))


def backfill(
    conn: psycopg.Connection,
    client: httpx.Client,
    root,
    *,
    limit: int,
    now=None,
    pause: float = PAUSE_S,
    sleep=time.sleep,
    on_item=None,
    max_failures: int = 3,
    disk_free=lambda path: shutil.disk_usage(path).free,
    min_free_bytes: float = MIN_FREE_BYTES,
    ids: list[str] | None = None,
) -> dict:
    """Fetch up to `limit` products not asked for yet, or exactly `ids` again
    (their stored detail is replaced)."""
    root = Path(root)
    now = now or (lambda: datetime.now(TAIPEI))
    summary = {"ok": 0, "not_found": 0, "error": 0, "failed": 0, "bytes": 0, "stopped_because": ""}
    log_dir = root / "raw" / "detail" / "_log"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{now().astimezone(TAIPEI).date().isoformat()}.jsonl"

    if not in_window(now()):
        summary["stopped_because"] = "outside window"
        return summary
    if ids is None:
        ids = candidates(conn, limit)  # conn autocommits: each product commits on its own
    else:
        ids = list(ids)[:limit]
        forget(conn, ids)
    consecutive = 0
    with open(log_path, "a", encoding="utf-8") as log:
        for i, food_id in enumerate(ids):
            if i:
                sleep(pause)
            if not in_window(now()):
                summary["stopped_because"] = "outside window"
                break
            if disk_free(root) < min_free_bytes:
                summary["stopped_because"] = "low disk space"
                break
            entry = {"food_id": food_id, "requested_at": now().isoformat()}
            t0 = time.monotonic()
            try:
                response, attempts = send_with_retry(
                    lambda f=food_id: client.post(URL, json=detail_body(f), headers=HEADERS),
                    f"detail {food_id}",
                    sleep,
                )
            except FetchError as exc:
                consecutive += 1
                summary["failed"] += 1
                log.write(json.dumps({**entry, "status": "error", "error": str(exc)}) + "\n")
                log.flush()
                if consecutive >= max_failures:
                    raise FetchError(f"{max_failures} failures in a row; last: {exc}") from exc
                continue
            consecutive = 0
            body = response.content
            try:
                message = parse_detail(body)
                with conn.transaction():
                    if message is None:
                        conn.execute(
                            "INSERT INTO core.detail_fetch (food_id, status, response_bytes)"
                            " VALUES (%s, 'not_found', %s)",
                            (food_id, len(body)),
                        )
                        status = "not_found"
                    else:
                        raw_path, photos = save_files(root, food_id, message)
                        store(conn, food_id, message, raw_path, photos, len(body))
                        status = "ok"
            except Exception as exc:  # noqa: BLE001 - one bad record must not block the queue
                # a poison record: note why and move on; it is not picked again
                status = "error"
                conn.execute(
                    "INSERT INTO core.detail_fetch (food_id, status, response_bytes, error)"
                    " VALUES (%s, 'error', %s, %s)",
                    (food_id, len(body), f"{type(exc).__name__}: {exc}"),
                )
            summary[status] += 1
            summary["bytes"] += len(body)
            entry.update(
                status=status,
                bytes=len(body),
                attempts=attempts,
                elapsed_s=round(time.monotonic() - t0, 3),
            )
            log.write(json.dumps(entry) + "\n")
            log.flush()
            if on_item:
                on_item(entry)
        else:
            summary["stopped_because"] = "limit" if len(ids) == limit else "no candidates left"
    return summary
