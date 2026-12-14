import json

import pytest

from petfood.db import migrate
from petfood.load_open import LoadError, load_snapshot, record_hash
from tests.conftest import write_snapshot


def product(food_id, **overrides):
    rec = {
        "ID": food_id,
        "fname": f"food {food_id}",
        "fitem": "零食",
        "fsource": "製造、加工",
        "fwcn": "0.1公斤",
        "fmat": "雞肉",
        "fnut": "粗蛋白 30%以上",
        "fusage1": "犬",
        "fusage2": "零食",
        "fusage3": "常溫",
        "forigin": "台灣",
        "flegalname": "【公司】好公司",
    }
    rec.update(overrides)
    return rec


def scalar(conn, sql, *params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


def test_migrations_apply_once(conn):
    assert migrate(conn) == []
    assert scalar(conn, "SELECT count(*) FROM meta.schema_migration") >= 1


def test_record_hash_ignores_key_order():
    assert record_hash({"a": 1, "b": "犬"}) == record_hash({"b": "犬", "a": 1})
    assert record_hash({"a": 1}) != record_hash({"a": 2})


def test_first_load_makes_every_product_a_new_current_version(conn, tmp_path):
    snap = write_snapshot(tmp_path, "2026-12-13", [product("F1"), product("F2"), product("F3")])

    result = load_snapshot(conn, snap)

    assert (result.status, result.added, result.changed, result.removed) == ("loaded", 3, 0, 0)
    assert scalar(conn, "SELECT count(*) FROM core.product") == 3
    assert scalar(conn, "SELECT min(version_since)::text FROM core.product") == "2026-12-13"


def test_loading_the_same_snapshot_again_changes_nothing(conn, tmp_path):
    snap = write_snapshot(tmp_path, "2026-12-13", [product("F1"), product("F2")])
    load_snapshot(conn, snap)

    again = load_snapshot(conn, snap)

    assert again.status == "already_loaded"
    assert scalar(conn, "SELECT count(*) FROM core.product_version") == 2
    assert scalar(conn, "SELECT count(*) FROM raw.open_snapshot") == 1


def test_next_snapshot_closes_changed_and_removed_versions_and_adds_new_ones(conn, tmp_path):
    load_snapshot(
        conn, write_snapshot(tmp_path, "2026-12-13", [product("F1"), product("F2"), product("F3")])
    )
    day2 = [product("F2", fnut="粗蛋白 32%以上"), product("F3"), product("F4")]

    result = load_snapshot(conn, write_snapshot(tmp_path, "2026-12-14", day2))

    assert (result.added, result.changed, result.removed, result.unchanged) == (1, 1, 1, 1)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT record->>'fnut', valid_from::text, valid_to::text, is_current"
            " FROM core.product_version WHERE food_id = 'F2' ORDER BY valid_from"
        )
        assert cur.fetchall() == [
            ("粗蛋白 30%以上", "2026-12-13", "2026-12-14", False),
            ("粗蛋白 32%以上", "2026-12-14", None, True),
        ]
        cur.execute(
            "SELECT valid_to::text, is_current FROM core.product_version WHERE food_id='F1'"
        )
        assert cur.fetchall() == [("2026-12-14", False)]
        cur.execute("SELECT food_id FROM core.product ORDER BY food_id")
        assert [r[0] for r in cur.fetchall()] == ["F2", "F3", "F4"]
        cur.execute("SELECT added, changed, removed FROM raw.open_snapshot ORDER BY snapshot_date")
        assert cur.fetchall() == [(3, 0, 0), (1, 1, 1)]


def test_a_product_that_comes_back_gets_a_new_version(conn, tmp_path):
    load_snapshot(conn, write_snapshot(tmp_path, "2026-12-13", [product("F1")]))
    load_snapshot(conn, write_snapshot(tmp_path, "2026-12-14", [product("F2")]))

    result = load_snapshot(
        conn, write_snapshot(tmp_path, "2026-12-15", [product("F1"), product("F2")])
    )

    assert result.added == 1
    assert scalar(conn, "SELECT count(*) FROM core.product_version WHERE food_id='F1'") == 2


def test_an_older_snapshot_than_the_latest_is_refused(conn, tmp_path):
    load_snapshot(conn, write_snapshot(tmp_path, "2026-12-14", [product("F1")]))

    with pytest.raises(LoadError, match="older"):
        load_snapshot(conn, write_snapshot(tmp_path, "2026-12-13", [product("F1")]))


def test_a_snapshot_whose_row_count_disagrees_with_its_manifest_is_refused(conn, tmp_path):
    snap = write_snapshot(tmp_path, "2026-12-13", [product("F1"), product("F2")])
    manifest = json.loads((snap / "manifest.json").read_text())
    manifest["total_rows"] = 3
    (snap / "manifest.json").write_text(json.dumps(manifest))

    with pytest.raises(LoadError, match="manifest"):
        load_snapshot(conn, snap)
    assert scalar(conn, "SELECT count(*) FROM core.product_version") == 0


def test_duplicate_food_ids_in_a_snapshot_are_refused(conn, tmp_path):
    snap = write_snapshot(tmp_path, "2026-12-13", [product("F1"), product("F1", fname="other")])

    with pytest.raises(LoadError, match="duplicate"):
        load_snapshot(conn, snap)


def test_public_view_masks_individual_filers(conn, tmp_path):
    rows = [product("F1", flegalname="【個人】王小明"), product("F2", flegalname="【公司】好公司")]
    load_snapshot(conn, write_snapshot(tmp_path, "2026-12-13", rows))

    with conn.cursor() as cur:
        cur.execute("SELECT food_id, filer_type, filer_name FROM core.product_public ORDER BY 1")
        assert cur.fetchall() == [("F1", "individual", "個人申報者"), ("F2", "company", "好公司")]
        cur.execute("SELECT filer_name FROM core.product WHERE food_id = 'F1'")
        assert cur.fetchone()[0] == "王小明"


def test_connections_autocommit_so_transaction_blocks_are_real_transactions():
    from petfood import db
    from tests.conftest import TEST_DSN

    with db.connect(TEST_DSN) as c:
        assert c.autocommit is True
