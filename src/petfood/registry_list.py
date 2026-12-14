"""Fetch source ② (the pet food registry's list API), newest updates first.

The list is used in the back end only (ADR 0001), and this module keeps the load
on the registry small: one request at a time, a pause between pages, an honest
User-Agent, and no photos (the list endpoint carries none).

A full run reads every page sorted by `FoodID`, which is unique, so paging is
stable. An incremental run reads newest `UpdateDate` first and stops at the first
page whose oldest update is older than `since`; `UpdateDate` has ties (bulk
edits share one second), so a tied row can be missed there until the next full
run. Pages are saved exactly as received
into `<run_id>.partial/`, renamed to `<run_id>/` when the run finishes.
"""

import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from petfood.http import USER_AGENT, FetchError, send_with_retry

URL = "https://petfood.moa.gov.tw/Handler/Web/FoodHandler.ashx"
REFERER = "https://petfood.moa.gov.tw/Web/Food"
PAGE_SIZE = 200
PAUSE_S = 3.0
TIMEOUT_S = 60.0


# Sent with every request, so any client gets them right.
HEADERS = {
    "User-Agent": USER_AGENT,
    "X-Requested-With": "XMLHttpRequest",
    "Referer": REFERER,
}


def make_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_S)


FULL_ORDER = ("FoodID", "asc")  # unique, and new ids land at the end: stable paging
INCREMENTAL_ORDER = ("UpdateDate", "desc")  # newest first; UpdateDate has ties (ADR 0002)


def list_body(page: int, page_size: int, order: tuple[str, str] = INCREMENTAL_ORDER) -> dict:
    """The JSON the site's own search page sends (the API requires a sort order)."""
    return {
        "Method": "FoodData",
        "Param": {
            "action": "getFoodDataList",
            "FoodStatus": "9",
            "CompanyID": "",
            "currentPage": page,
            "pageSize": page_size,
            "orderByColumn": order[0],
            "sortDirection": order[1],
            "OpenFlag": "",
            "SourceType": "",
            "ItemType": "",
            "CompanyName": "",
            "Compilation": "",
            "Suitable": "",
            "KeyWord": "",
        },
    }


def parse_list_page(body: bytes) -> tuple[list[dict], int]:
    """Return (rows, total_size). `Message` is JSON encoded inside the JSON."""
    try:
        outer = json.loads(body)
    except json.JSONDecodeError as exc:
        raise FetchError(f"list page is not valid JSON: {exc}") from exc
    if not isinstance(outer, dict) or outer.get("Success") is not True:
        raise FetchError(f"list page has Success != true: {body[:200]!r}")
    rows = json.loads(outer["Message"])
    if not isinstance(rows, list):
        raise FetchError(f"list page Message is not a list: {body[:200]!r}")
    return rows, int(outer.get("totalSize") or 0)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def fetch_list(
    client: httpx.Client,
    out_root,
    run_id: str,
    *,
    since: str | None = None,
    page_size: int = PAGE_SIZE,
    pause: float = PAUSE_S,
    sleep=time.sleep,
    on_page=None,
    max_pages: int | None = None,
) -> Path:
    out_root = Path(out_root)
    final = out_root / run_id
    partial = out_root / f"{run_id}.partial"
    if final.exists():
        raise FetchError(f"{final} already exists")
    for leftover in out_root.glob("*.partial") if out_root.exists() else []:
        shutil.rmtree(leftover)  # runs that crashed; only one fetch runs at a time
    partial.mkdir(parents=True)

    order = FULL_ORDER if since is None else INCREMENTAL_ORDER
    seen_ids: set[str] = set()
    duplicate_rows = 0
    started_at = _now()
    rows_total = total_size = 0
    page = 0
    stopped_because = ""
    with open(partial / "fetch_log.jsonl", "w", encoding="utf-8") as log:
        while True:
            page += 1
            body_json = list_body(page, page_size, order)
            requested_at = _now()
            t0 = time.monotonic()
            response, attempts = send_with_retry(
                lambda b=body_json: client.post(URL, json=b, headers=HEADERS),
                f"list page {page}",
                sleep,
            )
            elapsed = time.monotonic() - t0
            rows, total_size = parse_list_page(response.content)
            (partial / f"page-{page:04d}.json").write_bytes(response.content)
            oldest = min((r.get("UpdateDate") or "" for r in rows), default="")
            entry = {
                "page": page,
                "requested_at": requested_at,
                "elapsed_s": round(elapsed, 3),
                "http_status": response.status_code,
                "bytes": len(response.content),
                "rows": len(rows),
                "oldest_update": oldest,
                "attempts": attempts,
            }
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            log.flush()
            if on_page:
                on_page(entry)
            rows_total += len(rows)
            for r in rows:
                if r.get("FoodID") in seen_ids:
                    duplicate_rows += 1
                seen_ids.add(r.get("FoodID"))

            if len(rows) < page_size:
                stopped_because = "short page"
            elif page * page_size >= total_size:
                stopped_because = "reached total"
            elif since is not None and oldest < since:
                stopped_because = "reached since"
            elif max_pages is not None and page >= max_pages:
                stopped_because = "max pages"
            if stopped_because:
                break
            sleep(pause)

    manifest = {
        "source": "registry_list",
        "url": URL,
        "run_id": run_id,
        "mode": "full" if since is None else "incremental",
        "since": since,
        "order_by": " ".join(order),
        "page_size": page_size,
        "pages": page,
        "rows": rows_total,
        "total_size": total_size,
        "duplicate_rows": duplicate_rows,
        "stopped_because": stopped_because,
        "started_at": started_at,
        "finished_at": _now(),
    }
    (partial / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    partial.rename(final)
    return final
