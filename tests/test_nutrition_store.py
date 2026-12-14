from petfood import nutrition
from petfood.load_open import load_snapshot
from petfood.nutrition_store import parse_current
from tests.conftest import write_snapshot
from tests.test_load_open import product


def rows(conn, sql):
    return conn.execute(sql).fetchall()


def test_parses_current_versions_and_picks_one_value_per_nutrient(conn, tmp_path):
    text = (
        "每一份量\t50\t公克\r\n每份 熱量\t170\t大卡(kcal)\r\n蛋白質\t31.8\t公克(g)\r\n"
        "每100公克 熱量\t340\t大卡(kcal)\r\n蛋白質\t63.5\t公克(g)\r\n"
    )
    load_snapshot(
        conn,
        write_snapshot(
            tmp_path, "2026-12-13", [product("F1", fnut=text), product("F2", fnut="詳見包裝")]
        ),
    )

    stats = parse_current(conn)

    assert stats == {"parsed": 2, "values": 4}
    assert rows(
        conn, "SELECT food_id, nutrient, per_100g::float FROM core.product_nutrient ORDER BY 1, 2"
    ) == [("F1", "energy", 340.0), ("F1", "protein", 63.5)]
    assert rows(conn, "SELECT food_id, n_values FROM core.nutrition_parse ORDER BY 1") == [
        ("F1", 4),
        ("F2", 0),
    ]


def test_only_new_versions_are_parsed(conn, tmp_path):
    load_snapshot(
        conn,
        write_snapshot(
            tmp_path,
            "2026-12-13",
            [product("F1", fnut="粗蛋白 30%以上"), product("F2", fnut="粗蛋白 20%以上")],
        ),
    )
    parse_current(conn)
    load_snapshot(
        conn,
        write_snapshot(
            tmp_path,
            "2026-12-14",
            [product("F1", fnut="粗蛋白 32%以上"), product("F2", fnut="粗蛋白 20%以上")],
        ),
    )

    stats = parse_current(conn)

    assert stats["parsed"] == 1
    assert rows(conn, "SELECT food_id, per_100g::float FROM core.product_nutrient ORDER BY 1") == [
        ("F1", 32.0),
        ("F2", 20.0),
    ]


def test_a_new_parser_version_reparses_everything(conn, tmp_path, monkeypatch):
    load_snapshot(conn, write_snapshot(tmp_path, "2026-12-13", [product("F1"), product("F2")]))
    parse_current(conn)
    monkeypatch.setattr(nutrition, "PARSER_VERSION", "test-next")

    assert parse_current(conn)["parsed"] == 2
    assert rows(conn, "SELECT DISTINCT parser_version FROM core.nutrition_parse") == [
        ("test-next",)
    ]
