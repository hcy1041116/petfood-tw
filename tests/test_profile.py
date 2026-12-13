import json

from petfood.profile import EXPECTED_COLUMNS, compare, is_blank, load_rows, profile


def row(food_id, **overrides):
    base = {col: "x" for col in EXPECTED_COLUMNS}
    base["ID"] = food_id
    base.update(overrides)
    return base


def test_blank_means_missing_empty_or_whitespace_only():
    assert is_blank(None)
    assert is_blank("")
    assert is_blank("  \r\n\t")
    assert not is_blank("0")
    assert not is_blank("犬")


def test_profile_counts_rows_blanks_per_column_and_duplicate_ids():
    rows = [row("F1", fnut=""), row("F2", fnut="  ", fmat=None), row("F2"), row("F3")]

    p = profile(rows)

    assert p["total_rows"] == 4
    assert p["unique_ids"] == 3
    assert p["duplicate_ids"] == {"count": 1, "sample": ["F2"]}
    assert p["blank_counts"]["fnut"] == 2
    assert p["blank_counts"]["fmat"] == 1
    assert p["blank_counts"]["fname"] == 0
    assert list(p["blank_counts"]) == list(EXPECTED_COLUMNS)


def test_profile_reports_columns_that_appear_or_disappear():
    extra = row("F1", UpdateDate="2026-12-13")
    missing = row("F2")
    del missing["forigin"]

    p = profile([extra, missing])

    assert p["unexpected_columns"] == ["UpdateDate"]
    assert p["missing_columns"] == {"forigin": 1}


def test_compare_finds_added_removed_and_changed_products():
    old = [row("F1"), row("F2", fname="old name"), row("F3")]
    new = [row("F2", fname="new name"), row("F3"), row("F4")]

    c = compare(new, old)

    assert c["added"] == {"count": 1, "sample": ["F4"]}
    assert c["removed"] == {"count": 1, "sample": ["F1"]}
    assert c["changed"]["count"] == 1
    assert c["changed"]["sample"] == ["F2"]
    assert c["changed"]["by_column"] == {"fname": 1}


def test_load_rows_reads_every_page_in_numeric_order_and_skips_non_lists(tmp_path):
    (tmp_path / "page-10.json").write_text(json.dumps([row("F3")]))
    (tmp_path / "page-2.json").write_text(json.dumps([row("F2")]))
    (tmp_path / "page-1.json").write_text(json.dumps([row("F1")]))
    (tmp_path / "manifest.json").write_text(json.dumps({"total_rows": 3}))

    rows = load_rows(tmp_path)

    assert [r["ID"] for r in rows] == ["F1", "F2", "F3"]
