from petfood.load_list import load_list_run
from petfood.load_open import load_snapshot
from petfood.nutrition_store import parse_current
from petfood.rules import run_rules
from tests.conftest import write_snapshot
from tests.test_load_list import write_run
from tests.test_load_open import product
from tests.test_registry_list import listing

GOOD_NUT = "粗蛋白 30%以上、粗脂肪 10%以上、粗纖維 5%以下、粗灰分 8%以下、水分 10%以下"


def setup(conn, tmp_path, products, listings=None, date="2026-12-14"):
    load_snapshot(conn, write_snapshot(tmp_path / "open", date, products))
    if listings is None:
        listings = [listing(p["ID"], "2026-12-01 10:00:00", FoodName=p["fname"]) for p in products]
    if listings:
        load_list_run(conn, write_run(tmp_path / "list", f"run-{date}", listings))
    parse_current(conn)


def open_issues(conn, rule=None):
    sql = "SELECT food_id, rule_id, field, severity FROM review.issue WHERE status = 'open'"
    if rule:
        sql += f" AND rule_id = '{rule}'"
    return sorted(conn.execute(sql).fetchall())


def test_clean_product_has_no_issues(conn, tmp_path):
    setup(conn, tmp_path, [product("F1", fnut=GOOD_NUT)])

    run_rules(conn)

    assert open_issues(conn) == []


def test_r1_missing_required_fields(conn, tmp_path):
    setup(conn, tmp_path, [product("F1", fmat="  ", fusage1="", fnut=GOOD_NUT)])

    run_rules(conn)

    assert open_issues(conn, "R1") == [
        ("F1", "R1", "ingredients", "error"),
        ("F1", "R1", "suitable_for", "error"),
    ]


def test_r2_nutrition_text_without_any_number(conn, tmp_path):
    setup(
        conn,
        tmp_path,
        [product("F1", fnut="熱量、蛋白質、脂質、碳水化合物、水分"), product("F2", fnut=GOOD_NUT)],
    )

    run_rules(conn)

    assert open_issues(conn, "R2") == [("F1", "R2", "nutrition_text", "warn")]


def test_r3_impossible_amounts(conn, tmp_path):
    setup(
        conn,
        tmp_path,
        [
            product("F1", fnut="每100公克 脂肪\t306.25\t公克(g)\r\n"),  # one value over 100
            product(
                "F2", fnut="粗蛋白 60%以上、粗脂肪 30%以上、水分 15%"
            ),  # lower bounds sum to 105
            product("F3", fnut="蛋白質 2%以上、水分 96%以下、灰分 5%以下"),  # max bounds may add up
        ],
    )

    run_rules(conn)

    assert open_issues(conn, "R3") == [
        ("F1", "R3", "fat", "error"),
        ("F2", "R3", "nutrition_sum", "error"),
    ]


def test_r4_moisture_against_the_registrys_own_category_definition(conn, tmp_path):
    semi = "半溼性飼糧(水分含量20-35％)"
    setup(
        conn,
        tmp_path,
        [
            product("F1", fitem=semi, fnut="粗蛋白 20%以上、水分 40%"),  # outside 20-35
            product("F2", fitem=semi, fnut="粗蛋白 20%以上、水分 30%以下"),  # fine
            product(
                "F3", fitem="乾飼糧", fnut="粗蛋白 20%以上、水分 25%以上"
            ),  # semi-moist by definition
            product("F4", fitem="乾飼糧", fnut="粗蛋白 20%以上、水分 10%以下"),  # fine
            product("F5", fitem="罐頭", fnut="粗蛋白 2%以上、水分 85%以下"),  # no rule for cans
        ],
    )

    run_rules(conn)

    assert open_issues(conn, "R4") == [
        ("F1", "R4", "moisture", "warn"),
        ("F3", "R4", "moisture", "warn"),
    ]


def test_r5_species_not_dog_or_cat(conn, tmp_path):
    setup(
        conn,
        tmp_path,
        [
            product("F1", fusage1="寵物", fnut=GOOD_NUT),
            product("F2", fusage1="全齡貓", fnut=GOOD_NUT),
        ],
    )

    run_rules(conn)

    assert open_issues(conn, "R5") == [("F1", "R5", "suitable_for", "warn")]


def test_r6_sources_that_disagree(conn, tmp_path):
    products = [
        product("F1", fnut=GOOD_NUT),
        product("F2", fnut=GOOD_NUT),
        product("F3", fname="經典牛", fnut=GOOD_NUT),
    ]
    listings = [
        listing("F2", "2026-12-01 10:00:00", FoodName="food F2"),
        listing("F3", "2026-12-01 10:00:00", FoodName="壯壯牛"),
        listing("F9", "2026-12-01 10:00:00"),
    ]
    setup(conn, tmp_path, products, listings)

    run_rules(conn)

    assert open_issues(conn, "R6") == [
        ("F1", "R6", "only_in_open_data", "warn"),
        ("F3", "R6", "name", "warn"),
        ("F9", "R6", "only_in_registry_list", "warn"),
    ]


def test_rerunning_does_not_duplicate_and_fixed_data_resolves(conn, tmp_path):
    setup(conn, tmp_path, [product("F1", fmat="", fnut=GOOD_NUT)], date="2026-12-13")
    run_rules(conn)
    run_rules(conn)
    assert conn.execute("SELECT count(*) FROM review.issue").fetchone()[0] == 1

    load_snapshot(
        conn,
        write_snapshot(
            tmp_path / "open", "2026-12-14", [product("F1", fmat="雞肉", fnut=GOOD_NUT)]
        ),
    )
    parse_current(conn)
    counts = run_rules(conn)

    assert conn.execute("SELECT status FROM review.issue").fetchall() == [("resolved",)]
    assert counts["resolved"] == 1


def test_an_issue_that_comes_back_is_reopened_not_duplicated(conn, tmp_path):
    setup(conn, tmp_path, [product("F1", fmat="", fnut=GOOD_NUT)], date="2026-12-13")
    run_rules(conn)
    load_snapshot(
        conn,
        write_snapshot(
            tmp_path / "open", "2026-12-14", [product("F1", fmat="雞肉", fnut=GOOD_NUT)]
        ),
    )
    parse_current(conn)
    run_rules(conn)
    load_snapshot(
        conn,
        write_snapshot(tmp_path / "open", "2026-12-15", [product("F1", fmat="", fnut=GOOD_NUT)]),
    )
    parse_current(conn)

    run_rules(conn)

    assert conn.execute("SELECT status, resolved_at FROM review.issue").fetchall() == [
        ("open", None)
    ]


def test_r3_sum_allows_rounding(conn, tmp_path):
    # A20180100149: stated amounts add up to 100.7 %
    setup(
        conn,
        tmp_path,
        [
            product(
                "F1", fnut="粗蛋白質10.5%\r\n粗脂肪0.1%\r\n粗纖維1.0%\r\n粗灰份2.0%\r\n水份87.1%"
            )
        ],
    )

    run_rules(conn)

    assert open_issues(conn, "R3") == []
