import json

import httpx
import pytest

from petfood.http import FetchError
from petfood.registry_list import fetch_list


def listing(food_id, updated, **overrides):
    row = {
        "TotalCount": 0,
        "OpenFlagOrderBy": 0,
        "Companyid": "C1",
        "CompanyName": "好公司",
        "CompanyTypeName": "公司",
        "OpenFlag": "上架",
        "FoodID": food_id,
        "FoodName": f"food {food_id}",
        "ItemType": "5",
        "SourceType": "1",
        "FoodStatus": "9",
        "UpdateDate": updated,
        "UpdateUser": "U1",
    }
    row.update(overrides)
    return row


def rows_newest_first(n):
    # F0..F{n-1}, F0 updated most recently
    return [
        listing(f"F{i}", f"2026-12-{14 - i // 10:02d} {23 - i % 10:02d}:00:00") for i in range(n)
    ]


def serve(rows, *, success=True):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append({"body": body, "headers": dict(request.headers)})
        p = body["Param"]
        start = (p["currentPage"] - 1) * p["pageSize"]
        page = rows[start : start + p["pageSize"]]
        payload = {
            "Success": success,
            "Message": json.dumps(page, ensure_ascii=False) if success else "null",
            "RowCount": str(len(page)),
            "totalSize": str(len(rows)),
        }
        return httpx.Response(200, content=json.dumps(payload, ensure_ascii=False).encode())

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def no_sleep(_s):
    pass


def manifest(folder):
    return json.loads((folder / "manifest.json").read_text())


def test_full_run_pages_until_a_short_page(tmp_path):
    client, seen = serve(rows_newest_first(25))

    run = fetch_list(client, tmp_path, "r1", page_size=10, pause=0, sleep=no_sleep)

    assert sorted(p.name for p in run.glob("page-*.json")) == [
        "page-0001.json",
        "page-0002.json",
        "page-0003.json",
    ]
    m = manifest(run)
    assert (m["mode"], m["rows"], m["total_size"], m["stopped_because"]) == (
        "full",
        25,
        25,
        "short page",
    )
    assert len(seen) == 3


def test_request_matches_the_site_and_is_honest_about_who_asks(tmp_path):
    client, seen = serve(rows_newest_first(5))

    fetch_list(client, tmp_path, "r1", page_size=10, pause=0, sleep=no_sleep)

    p = seen[0]["body"]["Param"]
    assert seen[0]["body"]["Method"] == "FoodData"
    # a full run sorts by the unique food id: UpdateDate has ties (ADR 0002)
    assert (p["action"], p["orderByColumn"], p["sortDirection"]) == (
        "getFoodDataList",
        "FoodID",
        "asc",
    )
    assert (p["currentPage"], p["pageSize"], p["FoodStatus"]) == (1, 10, "9")
    headers = seen[0]["headers"]
    assert headers["x-requested-with"] == "XMLHttpRequest"
    assert headers["user-agent"].startswith("petfood-tw-research")


def test_waits_between_pages(tmp_path):
    client, _ = serve(rows_newest_first(25))
    waits = []

    fetch_list(client, tmp_path, "r1", page_size=10, pause=3, sleep=waits.append)

    assert waits == [3, 3]


def test_incremental_run_stops_once_a_page_reaches_older_than_since(tmp_path):
    rows = rows_newest_first(40)  # 12-14 for F0-F9, 12-13 for F10-F19, ...
    client, seen = serve(rows)

    run = fetch_list(
        client, tmp_path, "r1", since="2026-12-13 20:00:00", page_size=10, pause=0, sleep=no_sleep
    )

    m = manifest(run)
    assert (m["mode"], m["since"], m["stopped_because"]) == (
        "incremental",
        "2026-12-13 20:00:00",
        "reached since",
    )
    assert len(seen) == 2


def test_max_pages_stops_early_and_says_so(tmp_path):
    client, _ = serve(rows_newest_first(40))

    run = fetch_list(client, tmp_path, "r1", page_size=10, pause=0, sleep=no_sleep, max_pages=2)

    assert manifest(run)["stopped_because"] == "max pages"
    assert manifest(run)["rows"] == 20


def test_success_false_is_an_error(tmp_path):
    client, _ = serve(rows_newest_first(5), success=False)

    with pytest.raises(FetchError, match="Success"):
        fetch_list(client, tmp_path, "r1", page_size=10, pause=0, sleep=no_sleep)
    assert not (tmp_path / "r1").exists()


def test_incremental_run_sorts_newest_updates_first(tmp_path):
    client, seen = serve(rows_newest_first(5))

    fetch_list(
        client, tmp_path, "r1", since="2026-12-01 00:00:00", page_size=10, pause=0, sleep=no_sleep
    )

    p = seen[0]["body"]["Param"]
    assert (p["orderByColumn"], p["sortDirection"]) == ("UpdateDate", "desc")


def test_manifest_counts_rows_seen_twice(tmp_path):
    rows = rows_newest_first(15)
    rows[12] = rows[3]  # the server returned F3 on two pages
    client, _ = serve(rows)

    run = fetch_list(client, tmp_path, "r1", page_size=10, pause=0, sleep=no_sleep)

    assert (manifest(run)["rows"], manifest(run)["duplicate_rows"]) == (15, 1)


def test_leftover_partial_runs_are_removed(tmp_path):
    (tmp_path / "old-run.partial").mkdir()
    client, _ = serve(rows_newest_first(5))

    fetch_list(client, tmp_path, "r2", page_size=10, pause=0, sleep=no_sleep)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["r2"]
