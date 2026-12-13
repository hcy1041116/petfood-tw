"""Command line entry point: `uv run petfood <command>`."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from petfood import open_data, profile

TAIPEI = ZoneInfo("Asia/Taipei")


def _print_page(entry: dict) -> None:
    print(
        f"page {entry['page']:>2}  $skip={entry['skip']:>6}  rows={entry['rows']:>5}  "
        f"{entry['bytes'] / 1e6:6.2f} MB  {entry['elapsed_s']:6.1f} s  attempts={entry['attempts']}",
        flush=True,
    )


def fetch_open(args: argparse.Namespace) -> int:
    date = args.date or datetime.now(TAIPEI).date().isoformat()
    with open_data.make_client() as client:
        snap = open_data.fetch_snapshot(
            client,
            Path(args.out),
            date,
            page_size=args.page_size,
            pause=args.pause,
            force=args.force,
            on_page=_print_page,
        )
    manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    print(f"saved {manifest['total_rows']:,} rows in {manifest['pages']} pages to {snap}")
    return 0


def report_open(args: argparse.Namespace) -> int:
    snap = Path(args.snapshot)
    prof = profile.profile(profile.load_rows(snap))
    comparison = None
    if args.compare:
        comparison = profile.compare(profile.load_rows(snap), profile.load_rows(args.compare))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"open-{snap.name}"
    report = {
        "snapshot": str(snap),
        "compare_to": args.compare,
        "profile": prof,
        "comparison": comparison,
    }
    (out / f"{name}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md = profile.render_markdown(f"開放資料快照 {snap.name}", prof, comparison)
    (out / f"{name}.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"report written to {out / name}.md and .json")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="petfood")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch-open", help="download a full snapshot of source ① (open data)")
    p.add_argument("--out", default="data/raw/open", help="folder that holds one folder per date")
    p.add_argument("--date", help="snapshot folder name, default today in Asia/Taipei")
    p.add_argument("--page-size", type=int, default=open_data.PAGE_SIZE)
    p.add_argument("--pause", type=float, default=2.0, help="seconds between pages")
    p.add_argument("--force", action="store_true", help="replace a snapshot that already exists")
    p.set_defaults(func=fetch_open)

    p = sub.add_parser("report-open", help="profile a snapshot of source ①")
    p.add_argument("snapshot", help="snapshot folder, e.g. data/raw/open/2026-12-13")
    p.add_argument("--compare", help="another snapshot folder to diff against")
    p.add_argument("--out", default="data/reports")
    p.set_defaults(func=report_open)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except open_data.FetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
