"""Fetch source ① (MOA open data) as a full snapshot, page by page.

Each page is saved exactly as the server sent it, so later steps can always be
re-run from the raw bytes. A run writes into `<date>.partial/` and renames it to
`<date>/` only after the last page, so a folder without `.partial` is always a
complete snapshot.
"""

import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

BASE_URL = "https://data.moa.gov.tw/Service/OpenData/TransService.aspx"
UNIT_ID = "wxV177kLhEE3"
PAGE_SIZE = 9999  # the most rows the API returns per request
USER_AGENT = "petfood-tw-research/0.1"
TIMEOUT_S = 300.0  # pages took 8-21 s on 2026-12-12 but up to 83 s on 2026-12-13
RETRY_WAITS = (5, 15, 45)  # seconds to wait before each retry


class FetchError(RuntimeError):
    pass


def make_client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_S)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _get_page(client: httpx.Client, skip: int, top: int, sleep) -> tuple[httpx.Response, int]:
    """GET one page, retrying network errors and 429/5xx. Returns (response, attempts)."""
    params = {"UnitId": UNIT_ID, "IsTransData": "1", "$top": str(top), "$skip": str(skip)}
    problem = ""
    for attempt in range(1, len(RETRY_WAITS) + 2):
        try:
            response = client.get(BASE_URL, params=params)
            if response.status_code == 200:
                return response, attempt
            problem = f"HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                break  # 4xx other than 429 will not get better by retrying
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
        if attempt <= len(RETRY_WAITS):
            sleep(RETRY_WAITS[attempt - 1])
    raise FetchError(f"page at $skip={skip} failed after {attempt} attempts: {problem}")


def fetch_snapshot(
    client: httpx.Client,
    out_root: Path,
    snapshot_date: str,
    *,
    page_size: int = PAGE_SIZE,
    pause: float = 2.0,
    sleep=time.sleep,
    force: bool = False,
    on_page=None,
) -> Path:
    """Download every page into `out_root/snapshot_date/` and return that folder.

    Stops at the first page with fewer rows than `page_size`. Writes one
    `page-NN.json` per request, `fetch_log.jsonl` (one line per page) and
    `manifest.json` (totals).
    """
    out_root = Path(out_root)
    final = out_root / snapshot_date
    partial = out_root / f"{snapshot_date}.partial"
    if final.exists() and not force:
        raise FetchError(f"{final} already exists; use --force (force=True) to fetch it again")
    if partial.exists():
        shutil.rmtree(partial)  # leftover of a run that crashed
    partial.mkdir(parents=True)

    started_at = _utc_now()
    total_rows = total_bytes = 0
    page = 0
    with open(partial / "fetch_log.jsonl", "w", encoding="utf-8") as log:
        while True:
            skip = page * page_size
            requested_at = _utc_now()
            t0 = time.monotonic()
            response, attempts = _get_page(client, skip, page_size, sleep)
            elapsed = time.monotonic() - t0
            body = response.content

            try:
                rows = json.loads(body)
            except json.JSONDecodeError as exc:
                raise FetchError(f"page at $skip={skip} is not valid JSON: {exc}") from exc
            if not isinstance(rows, list):
                raise FetchError(f"page at $skip={skip} is not a JSON list: {body[:200]!r}")

            (partial / f"page-{page:02d}.json").write_bytes(body)
            entry = {
                "page": page,
                "skip": skip,
                "top": page_size,
                "requested_at": requested_at,
                "elapsed_s": round(elapsed, 3),
                "http_status": response.status_code,
                "bytes": len(body),
                "rows": len(rows),
                "attempts": attempts,
            }
            log.write(json.dumps(entry) + "\n")
            log.flush()
            if on_page:
                on_page(entry)
            total_rows += len(rows)
            total_bytes += len(body)
            page += 1

            if len(rows) < page_size:
                break
            sleep(pause)

    if total_rows == 0:
        shutil.rmtree(partial)
        raise FetchError("the open data API returned no rows at all")

    manifest = {
        "source": "moa_open_data",
        "url": BASE_URL,
        "unit_id": UNIT_ID,
        "snapshot_date": snapshot_date,
        "page_size": page_size,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "pages": page,
        "total_rows": total_rows,
        "total_bytes": total_bytes,
    }
    (partial / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if final.exists():
        shutil.rmtree(final)
    partial.rename(final)
    return final
