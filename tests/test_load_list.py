import json

from petfood.load_list import coverage, load_list_run, watermark
from petfood.load_open import load_snapshot
from tests.conftest import write_snapshot
from tests.test_load_open import product
from tests.test_registry_list import listing


def write_run(root, run_id, rows, mode="full"):
    folder = root / run_id
    folder.mkdir(parents=True)
    payload = {
        "Success": True,
        "Message": json.dumps(rows, ensure_ascii=False),
        "RowCount": str(len(rows)),
        "totalSize": str(len(rows)),
    }
    (folder / "page-0001.json").write_text(json.dumps(payload, ensure_ascii=False))
    m = {"run_id": run_id, "mode": mode, "rows": len(rows), "pages": 1}
    (folder / "manifest.json").write_text(json.dumps(m))
    return folder


def fetch_all(conn, sql, *params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def test_load_cleans_names_codes_and_time(conn, tmp_path):
    rows = [
        listing("F1", "2026-12-14 08:30:00", FoodName="雞&amp 鮪魚", ItemType="3 ", OpenFlag="下架")
    ]

    r = load_list_run(conn, write_run(tmp_path, "r1", rows))

    assert (r.status, r.rows, r.upserted) == ("loaded", 1, 1)
    assert fetch_all(
        conn,
        "SELECT food_name, item_type, open_flag, to_char(updated_at AT TIME ZONE 'Asia/Taipei',"
        " 'YYYY-MM-DD HH24:MI:SS') FROM core.registry_listing",
    ) == [("雞& 鮪魚", "3", "下架", "2026-12-14 08:30:00")]


def test_an_older_update_never_overwrites_a_newer_one(conn, tmp_path):
    load_list_run(conn, write_run(tmp_path, "r1", [listing("F1", "2026-12-14 10:00:00")]))

    r = load_list_run(
        conn, write_run(tmp_path, "r2", [listing("F1", "2026-12-13 10:00:00", OpenFlag="下架")])
    )

    assert r.upserted == 0
    assert fetch_all(conn, "SELECT open_flag, last_run_id FROM core.registry_listing") == [
        ("上架", "r1")
    ]


def test_same_food_id_twice_in_a_run_keeps_the_newest(conn, tmp_path):
    rows = [
        listing("F1", "2026-12-14 10:00:00", OpenFlag="下架"),
        listing("F1", "2026-12-13 10:00:00"),
    ]

    load_list_run(conn, write_run(tmp_path, "r1", rows))

    assert fetch_all(conn, "SELECT open_flag FROM core.registry_listing") == [("下架",)]


def test_loading_a_run_twice_is_a_no_op(conn, tmp_path):
    run = write_run(tmp_path, "r1", [listing("F1", "2026-12-14 10:00:00")])
    load_list_run(conn, run)

    assert load_list_run(conn, run).status == "already_loaded"


def test_watermark_is_the_newest_update_time(conn, tmp_path):
    assert watermark(conn) is None
    rows = [listing("F1", "2026-12-14 10:00:00"), listing("F2", "2026-12-13 09:00:00")]
    load_list_run(conn, write_run(tmp_path, "r1", rows))

    assert watermark(conn) == "2026-12-14 10:00:00"


def test_coverage_counts_products_in_each_source(conn, tmp_path):
    load_snapshot(
        conn,
        write_snapshot(
            tmp_path / "open", "2026-12-14", [product("F1"), product("F2"), product("F3")]
        ),
    )
    load_list_run(
        conn,
        write_run(
            tmp_path,
            "r1",
            [
                listing("F1", "2026-12-14 10:00:00", FoodName="food F1"),
                listing("F2", "2026-12-14 10:00:00", FoodName="another name", OpenFlag="下架"),
                listing("F9", "2026-12-14 10:00:00"),
            ],
        ),
    )

    c = coverage(conn)

    assert (c["both"], c["only_open"], c["only_list"]) == (2, 1, 1)
    assert c["only_open_sample"] == ["F3"]
    assert c["only_list_sample"] == ["F9"]
    assert c["name_mismatch"] == 1
    assert c["open_flag_in_both"] == {"上架": 1, "下架": 1}


def test_incremental_since_is_one_day_before_the_watermark():
    from petfood.cli import incremental_since

    assert incremental_since(None) is None
    assert incremental_since("2026-12-14 10:00:00") == "2026-12-13 10:00:00"


def test_name_comparison_ignores_width_entities_and_spacing(conn, tmp_path):
    load_snapshot(
        conn,
        write_snapshot(
            tmp_path / "open",
            "2026-12-14",
            [
                product("F1", fname="雞肉＆amp 鮪魚 85g\n"),
                product("F2", fname="鮭魚＆鰤魚   75g"),
                product("F3", fname="經典牛"),
            ],
        ),
    )
    load_list_run(
        conn,
        write_run(
            tmp_path,
            "r1",
            [
                listing("F1", "2026-12-14 10:00:00", FoodName="雞肉&amp 鮪魚 85g"),
                listing("F2", "2026-12-14 10:00:00", FoodName="鮭魚&鰤魚 75g"),
                listing("F3", "2026-12-14 10:00:00", FoodName="壯壯牛"),
            ],
        ),
    )

    c = coverage(conn)

    assert (c["name_mismatch"], c["name_mismatch_raw"]) == (1, 3)


def test_normalize_name_undoes_every_html_entity():
    from petfood.load_list import normalize_name

    assert normalize_name("INABA ＆lt 職人系列＆gt  ") == "INABA < 職人系列>"
    assert normalize_name("Vet＆#39 s Best") == "Vet' s Best"
    assert normalize_name(None) == ""
