import json
from datetime import datetime
from zoneinfo import ZoneInfo

from petfood import pipeline
from tests.conftest import write_snapshot

TPE = ZoneInfo("Asia/Taipei")


def test_list_mode_is_full_without_a_watermark_or_on_sundays():
    monday = datetime(2026, 12, 14, 6, 17, tzinfo=TPE)
    sunday = datetime(2026, 12, 20, 6, 17, tzinfo=TPE)

    assert pipeline.list_since(monday, None) is None
    assert pipeline.list_since(sunday, "2026-12-19 10:00:00") is None
    assert pipeline.list_since(monday, "2026-12-14 05:00:00") == "2026-12-13 05:00:00"


def test_fetch_open_reuses_a_finished_snapshot(tmp_path):
    write_snapshot(tmp_path / "raw" / "open", "2026-12-14", [{"ID": "F1"}])

    def boom(*_a, **_k):
        raise AssertionError("should not fetch again")

    result = pipeline.fetch_open(tmp_path, "2026-12-14", fetch=boom)

    assert result == {"snapshot": str(tmp_path / "raw" / "open" / "2026-12-14"), "fetched": False}


def test_fetch_open_fetches_when_missing(tmp_path):
    calls = []

    def fake_fetch(client, out_root, date, **_k):
        calls.append((out_root, date))
        folder = out_root / date
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"snapshot_date": date}))
        return folder

    result = pipeline.fetch_open(tmp_path, "2026-12-14", fetch=fake_fetch)

    assert calls == [(tmp_path / "raw" / "open", "2026-12-14")]
    assert result["fetched"] is True
