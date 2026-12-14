import json

import httpx
import pytest

from petfood import http as petfood_http
from petfood.open_data import FetchError, fetch_snapshot


def make_rows(n):
    return [{"ID": f"F{i:05d}", "fname": f"food {i}"} for i in range(n, 0, -1)]


def serve(rows, *, fail_first=0, status=200, body=None):
    """A fake open data endpoint that pages `rows` by $skip/$top."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] <= fail_first:
            return httpx.Response(503, text="busy")
        if body is not None:
            return httpx.Response(status, content=body)
        skip = int(request.url.params["$skip"])
        top = int(request.url.params["$top"])
        page = rows[skip : skip + top]
        return httpx.Response(status, content=json.dumps(page, ensure_ascii=False).encode())

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def no_sleep(_seconds):
    pass


def test_pages_until_a_short_page_and_keeps_bytes_as_received(tmp_path):
    rows = make_rows(25)
    client, calls = serve(rows)

    snap = fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    assert snap == tmp_path / "2026-12-13"
    assert sorted(p.name for p in snap.glob("page-*.json")) == [
        "page-00.json",
        "page-01.json",
        "page-02.json",
    ]
    assert json.loads((snap / "page-02.json").read_bytes()) == rows[20:25]
    manifest = json.loads((snap / "manifest.json").read_text())
    assert manifest["total_rows"] == 25
    assert manifest["pages"] == 3
    assert calls["n"] == 3


def test_fetch_log_has_one_line_per_page_with_time_bytes_and_rows(tmp_path):
    client, _ = serve(make_rows(25))

    snap = fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    log = [json.loads(line) for line in (snap / "fetch_log.jsonl").read_text().splitlines()]
    assert [entry["rows"] for entry in log] == [10, 10, 5]
    assert [entry["skip"] for entry in log] == [0, 10, 20]
    first = log[0]
    assert first["bytes"] == len((snap / "page-00.json").read_bytes())
    assert first["http_status"] == 200
    assert first["requested_at"].endswith("Z")
    assert first["elapsed_s"] >= 0


def test_exact_multiple_ends_on_an_empty_page(tmp_path):
    client, calls = serve(make_rows(20))

    snap = fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    manifest = json.loads((snap / "manifest.json").read_text())
    assert manifest["total_rows"] == 20
    assert calls["n"] == 3


def test_retries_a_busy_server_then_succeeds(tmp_path):
    client, calls = serve(make_rows(5), fail_first=2)
    waits = []

    snap = fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=waits.append)

    assert json.loads((snap / "manifest.json").read_text())["total_rows"] == 5
    assert waits == list(petfood_http.RETRY_WAITS[:2])
    assert calls["n"] == 3
    log = json.loads((snap / "fetch_log.jsonl").read_text().splitlines()[0])
    assert log["attempts"] == 3


def test_gives_up_after_retries_and_leaves_no_snapshot(tmp_path):
    client, _ = serve(make_rows(5), fail_first=99)

    with pytest.raises(FetchError, match="503"):
        fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    assert not (tmp_path / "2026-12-13").exists()


def test_a_body_that_is_not_a_list_is_an_error(tmp_path):
    client, _ = serve([], body=b'{"error": "maintenance"}')

    with pytest.raises(FetchError, match="not a JSON list"):
        fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)


def test_an_empty_dataset_is_an_error(tmp_path):
    client, _ = serve([])

    with pytest.raises(FetchError, match="no rows"):
        fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)


def test_refuses_to_overwrite_a_finished_snapshot_unless_forced(tmp_path):
    client, _ = serve(make_rows(5))
    fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    with pytest.raises(FetchError, match="already exists"):
        fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    client2, _ = serve(make_rows(7))
    snap = fetch_snapshot(
        client2, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep, force=True
    )
    assert json.loads((snap / "manifest.json").read_text())["total_rows"] == 7


def test_a_crashed_run_leaves_only_a_partial_folder_that_the_next_run_replaces(tmp_path):
    leftover = tmp_path / "2026-12-13.partial"
    leftover.mkdir()
    (leftover / "page-00.json").write_text("[]")
    client, _ = serve(make_rows(5))

    snap = fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=no_sleep)

    assert not leftover.exists()
    assert json.loads((snap / "manifest.json").read_text())["total_rows"] == 5


def test_a_client_error_is_not_retried(tmp_path):
    client, calls = serve([], status=404, body=b"not found")
    waits = []

    with pytest.raises(FetchError, match="404"):
        fetch_snapshot(client, tmp_path, "2026-12-13", page_size=10, pause=0, sleep=waits.append)

    assert calls["n"] == 1
    assert waits == []
