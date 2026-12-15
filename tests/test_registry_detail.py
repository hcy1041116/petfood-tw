import base64
import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from petfood.http import FetchError
from petfood.load_open import load_snapshot
from petfood.registry_detail import backfill, in_window
from tests.conftest import write_snapshot
from tests.test_load_open import product

TPE = ZoneInfo("Asia/Taipei")
NIGHT = datetime(2026, 12, 14, 2, 0, tzinfo=TPE)  # Monday 02:00
PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"


def detail_message(food_id, *, ename="BEEF", cfood="4974926010558 ", oem="Inaba Pet Food"):
    return {
        "_FoodDetail": [
            {
                "FoodID": food_id,
                "FoodName": "罐頭",
                "FoodEName": ename,
                "Companyid": "C1",
                "CompanyName": "好公司",
                "SourceType": "3",
                "ItemType": "3",
                "UnitQty": "0.1",
                "UnitQty_SEM": "",
                "UnitType": "W",
                "Material": "牛肉",
                "NutrientType": "2",
                "Nutrient": "",
                "Suitable": "犬",
                "Instructions": "",
                "Preservation": "",
                "PackingType": "N",
                "PackingFoodID": "",
                "PackingFoodName": None,
                "OemID": None,
                "OpenFlag": "上架",
                "OriginCountry": "JP",
                "FoodStatus": "9",
                "UpdateDate": "2026/12/09",
                "UpdateDate1": "2026-12-09T15:02:40.613",
                "UpdateUser": "u",
                "CFoodID": cfood,
                "Barcode": None,
            }
        ],
        "_Nutrient": [
            {
                "NutrientID": "R002N001",
                "NutrientName": "粗蛋白(以上)",
                "NutrientQty": "4.5",
                "NutrientQty_100": "",
                "NutrientUnit": "%",
            }
        ],
        "_Oems": [
            {"OemID": "O1", "OemName": oem, "StepID": "1", "StepName": "", "IsBlankOemID": 0}
        ],
        "_Files": [
            {
                "FileName": "IC353",
                "FileExt": ".PNG",
                "FileSize": len(PNG),
                "FileBase64string": base64.b64encode(PNG).decode(),
            }
        ],
        "FoodDataUnits": [{"UnitQty": "0.1", "UnitQty_SEM": "", "UnitType": "W"}],
    }


def serve(messages, *, fail=()):
    """messages: food_id -> message dict, or None for 'not found'."""
    calls = []

    def handler(request):
        food_id = json.loads(request.content)["Param"]["FoodID"]
        calls.append(food_id)
        if food_id in fail:
            return httpx.Response(503)
        msg = messages.get(food_id)
        payload = (
            {"Success": True, "Message": json.dumps(msg, ensure_ascii=False)}
            if msg
            else {"Success": False, "Message": "null"}
        )
        return httpx.Response(200, content=json.dumps(payload, ensure_ascii=False).encode())

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def no_sleep(_s):
    pass


def seed(conn, tmp_path, ids):
    load_snapshot(conn, write_snapshot(tmp_path / "open", "2026-12-14", [product(i) for i in ids]))


def fetch_all(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


def test_window_is_weeknights_and_weekends():
    assert in_window(datetime(2026, 12, 14, 2, 0, tzinfo=TPE))  # Mon 02:00
    assert in_window(datetime(2026, 12, 14, 7, 59, tzinfo=TPE))
    assert not in_window(datetime(2026, 12, 14, 8, 0, tzinfo=TPE))
    assert not in_window(datetime(2026, 12, 14, 18, 59, tzinfo=TPE))
    assert in_window(datetime(2026, 12, 14, 19, 0, tzinfo=TPE))
    assert in_window(datetime(2026, 12, 19, 12, 0, tzinfo=TPE))  # Saturday noon


def test_backfill_saves_english_name_maker_and_photo(conn, tmp_path):
    seed(conn, tmp_path, ["F1"])
    client, calls = serve({"F1": detail_message("F1")})

    summary = backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    assert summary["ok"] == 1 and calls == ["F1"]
    assert fetch_all(
        conn, "SELECT english_name, barcode, nutrient_type FROM core.product_detail"
    ) == [("BEEF", "4974926010558", "2")]
    assert fetch_all(conn, "SELECT seq, oem_name, step_id FROM core.product_maker") == [
        (1, "Inaba Pet Food", "1")
    ]
    ((seq, ext, size, sha, path),) = fetch_all(
        conn, "SELECT seq, ext, bytes, sha256, path FROM core.product_photo"
    )
    assert (seq, ext, size, sha) == (1, "png", len(PNG), hashlib.sha256(PNG).hexdigest())
    assert (tmp_path / path).read_bytes() == PNG


def test_raw_file_keeps_everything_but_the_base64(conn, tmp_path):
    seed(conn, tmp_path, ["F1"])
    client, _ = serve({"F1": detail_message("F1")})

    backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    ((raw_path,),) = fetch_all(conn, "SELECT raw_path FROM core.detail_fetch")
    raw = json.loads((tmp_path / raw_path).read_text())
    photo = raw["_Files"][0]
    assert "FileBase64string" not in photo
    assert photo["sha256"] == hashlib.sha256(PNG).hexdigest()
    assert (photo["repaired"], photo["size_matches_registry"]) == (False, True)
    assert raw["_FoodDetail"][0]["FoodEName"] == "BEEF"


def test_a_second_run_only_fetches_what_is_left(conn, tmp_path):
    seed(conn, tmp_path, ["F1", "F2", "F3"])
    messages = {i: detail_message(i) for i in ["F1", "F2", "F3"]}
    client, calls = serve(messages)

    backfill(conn, client, tmp_path, limit=2, now=lambda: NIGHT, sleep=no_sleep)
    backfill(conn, client, tmp_path, limit=2, now=lambda: NIGHT, sleep=no_sleep)

    assert sorted(calls) == ["F1", "F2", "F3"]
    assert len(calls) == 3


def test_not_found_is_recorded_and_not_asked_again(conn, tmp_path):
    seed(conn, tmp_path, ["F1"])
    client, calls = serve({"F1": None})

    first = backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)
    backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    assert first["not_found"] == 1
    assert calls == ["F1"]
    assert fetch_all(conn, "SELECT status FROM core.detail_fetch") == [("not_found",)]


def test_outside_the_window_nothing_is_requested(conn, tmp_path):
    seed(conn, tmp_path, ["F1"])
    client, calls = serve({"F1": detail_message("F1")})
    office_hours = datetime(2026, 12, 14, 10, 0, tzinfo=TPE)

    summary = backfill(conn, client, tmp_path, limit=10, now=lambda: office_hours, sleep=no_sleep)

    assert calls == []
    assert summary["stopped_because"] == "outside window"


def test_waits_between_requests(conn, tmp_path):
    seed(conn, tmp_path, ["F1", "F2"])
    client, _ = serve({i: detail_message(i) for i in ["F1", "F2"]})
    waits = []

    backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=waits.append, pause=3)

    assert waits == [3]


def test_stops_after_repeated_failures_but_keeps_what_it_got(conn, tmp_path):
    seed(conn, tmp_path, ["F1", "F2", "F3", "F4", "F5"])
    messages = {i: detail_message(i) for i in ["F1", "F2", "F3", "F4", "F5"]}
    client, _ = serve(messages, fail={"F4", "F3", "F2"})  # candidates go newest id first

    with pytest.raises(FetchError, match="3 failures in a row"):
        backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    assert fetch_all(conn, "SELECT food_id FROM core.detail_fetch") == [("F5",)]


def test_a_success_resets_the_failure_count(conn, tmp_path):
    ids = ["F1", "F2", "F3", "F4", "F5"]
    seed(conn, tmp_path, ids)
    client, _ = serve({i: detail_message(i) for i in ids}, fail={"F5", "F4", "F2", "F1"})

    summary = backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    assert (summary["ok"], summary["failed"]) == (1, 4)


def test_stops_before_the_disk_gets_too_full(conn, tmp_path):
    seed(conn, tmp_path, ["F1", "F2"])
    client, calls = serve({i: detail_message(i) for i in ["F1", "F2"]})
    free = iter([50e9, 10e9])  # plenty before the first product, too little before the second

    summary = backfill(
        conn,
        client,
        tmp_path,
        limit=10,
        now=lambda: NIGHT,
        sleep=no_sleep,
        disk_free=lambda _root: next(free),
        min_free_bytes=30e9,
    )

    assert calls == ["F2"]
    assert summary["stopped_because"] == "low disk space"


def test_each_product_is_committed_on_its_own(conn, tmp_path):
    """A crash mid-batch must not lose the products already fetched."""
    import psycopg

    from tests.conftest import TEST_DSN

    seed(conn, tmp_path, ["F1", "F2"])
    conn.commit()
    messages = {"F2": detail_message("F2")}

    def handler(request):
        food_id = json.loads(request.content)["Param"]["FoodID"]
        if food_id == "F1":
            raise RuntimeError("process killed")  # not a network error: no retry
        payload = {"Success": True, "Message": json.dumps(messages[food_id], ensure_ascii=False)}
        return httpx.Response(200, content=json.dumps(payload, ensure_ascii=False).encode())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError):
        backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    with psycopg.connect(TEST_DSN) as other:
        assert other.execute("SELECT food_id FROM core.detail_fetch").fetchall() == [("F2",)]


def test_a_broken_photo_is_skipped_but_the_rest_is_kept(conn, tmp_path):
    seed(conn, tmp_path, ["F1"])
    msg = detail_message("F1")
    msg["_Files"][0]["FileBase64string"] = "QUJD" + "A"  # 5 characters: not valid base64
    client, _ = serve({"F1": msg})

    summary = backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    assert summary["ok"] == 1
    assert fetch_all(conn, "SELECT english_name FROM core.product_detail") == [("BEEF",)]
    assert fetch_all(conn, "SELECT oem_name FROM core.product_maker") == [("Inaba Pet Food",)]
    assert fetch_all(conn, "SELECT count(*) FROM core.product_photo") == [(0,)]
    ((raw_path,),) = fetch_all(conn, "SELECT raw_path FROM core.detail_fetch")
    photo = json.loads((tmp_path / raw_path).read_text())["_Files"][0]
    assert "invalid base64" in photo["error"] and "FileBase64string" not in photo


def test_an_unexpected_error_on_one_product_does_not_block_the_queue(conn, tmp_path, monkeypatch):
    from petfood import registry_detail

    seed(conn, tmp_path, ["F1", "F2", "F3"])
    client, calls = serve({i: detail_message(i) for i in ["F1", "F2", "F3"]})
    real_store = registry_detail.store

    def store(conn_, food_id, *args):
        if food_id == "F2":
            raise ValueError("something nobody expected")
        return real_store(conn_, food_id, *args)

    monkeypatch.setattr(registry_detail, "store", store)

    summary = backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)
    again = backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)

    assert (summary["ok"], summary["error"]) == (2, 1)
    assert fetch_all(
        conn, "SELECT food_id, status, error FROM core.detail_fetch WHERE status <> 'ok'"
    ) == [("F2", "error", "ValueError: something nobody expected")]
    assert again["stopped_because"] == "no candidates left"
    assert calls.count("F2") == 1


def test_a_photo_mangled_by_the_servers_table_renaming_is_repaired():
    # F202611100018: the registry renames DataSet tables by plain text replacement
    # (Table -> _FoodDetail), which also hits "Table" inside a photo's base64
    from petfood.registry_detail import decode_photo

    original = base64.b64decode("TableABCQUJD")
    mangled = "_FoodDetailABCQUJD"

    data, repaired = decode_photo(mangled, len(original))

    assert (data, repaired) == (original, True)


def test_a_repair_is_accepted_only_when_the_size_matches():
    from petfood.registry_detail import decode_photo

    with pytest.raises(ValueError, match="invalid base64"):
        decode_photo("_FoodDetailABCQUJD", 999)


def test_a_normal_photo_is_not_marked_repaired():
    from petfood.registry_detail import decode_photo

    assert decode_photo(base64.b64encode(PNG).decode(), len(PNG)) == (PNG, False)


def test_refetching_given_ids_replaces_what_was_stored(conn, tmp_path):
    seed(conn, tmp_path, ["F1", "F2"])
    client, _ = serve({"F1": detail_message("F1", ename="OLD"), "F2": detail_message("F2")})
    backfill(conn, client, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep)
    client2, calls2 = serve({"F1": detail_message("F1", ename="NEW")})

    summary = backfill(
        conn, client2, tmp_path, limit=10, now=lambda: NIGHT, sleep=no_sleep, ids=["F1"]
    )

    assert calls2 == ["F1"] and summary["ok"] == 1
    assert fetch_all(conn, "SELECT food_id, english_name FROM core.product_detail ORDER BY 1") == [
        ("F1", "NEW"),
        ("F2", "BEEF"),
    ]
    assert fetch_all(conn, "SELECT count(*) FROM core.product_photo WHERE food_id = 'F1'") == [(1,)]


def test_a_clean_photo_is_kept_even_if_the_registry_size_is_off():
    # F202612040001: a complete JPEG of 675,116 bytes, the registry says 636,633
    from petfood.registry_detail import decode_photo

    assert decode_photo(base64.b64encode(PNG).decode(), len(PNG) + 7) == (PNG, False)
