"""Command line entry point: `uv run petfood <command>`."""

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from petfood import (
    db,
    embeddings,
    llm,
    llm_eval,
    load_list,
    load_open,
    nlsearch,
    nlsearch_eval,
    nutrition_eval,
    open_data,
    pipeline,
    profile,
    registry_detail,
    registry_list,
    retrieval_eval,
    review,
    review_flow,
    rules,
)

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


def db_migrate(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        applied = db.migrate(conn)
    print(f"applied: {applied}" if applied else "database is up to date")
    return 0


def load_open_cmd(args: argparse.Namespace) -> int:
    root = Path(args.root)
    folders = [Path(f) for f in args.snapshots] or sorted(
        p for p in root.iterdir() if p.is_dir() and not p.name.endswith(".partial")
    )
    with db.connect() as conn:
        db.migrate(conn)
        for folder in folders:
            r = load_open.load_snapshot(conn, folder)
            if r.status == "already_loaded":
                print(f"{r.snapshot_date}: already loaded")
            else:
                print(
                    f"{r.snapshot_date}: {r.row_count:,} rows  added={r.added:,}  "
                    f"changed={r.changed:,}  removed={r.removed:,}  unchanged={r.unchanged:,}"
                )
    return 0


def _print_list_page(entry: dict) -> None:
    print(
        f"page {entry['page']:>4}  rows={entry['rows']:>3}  oldest={entry['oldest_update']}  "
        f"{entry['elapsed_s']:5.1f} s  attempts={entry['attempts']}",
        flush=True,
    )


def incremental_since(watermark: str | None) -> str | None:
    """One day before the newest update loaded, so edits made around the cut are not missed."""
    if watermark is None:
        return None
    newest = datetime.strptime(watermark, "%Y-%m-%d %H:%M:%S")
    return (newest - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")


def fetch_list_cmd(args: argparse.Namespace) -> int:
    since = None
    if args.incremental:
        with db.connect() as conn:
            db.migrate(conn)
            since = incremental_since(load_list.watermark(conn))
    mode = "full" if since is None else "incremental"
    run_id = datetime.now(TAIPEI).strftime("%Y-%m-%dT%H%M%S") + f"-{mode}"
    print(f"{mode} run {run_id}" + (f" since {since}" if since else ""), flush=True)
    with registry_list.make_client() as client:
        run = registry_list.fetch_list(
            client,
            Path(args.out),
            run_id,
            since=since,
            pause=args.pause,
            max_pages=args.max_pages,
            on_page=_print_list_page,
        )
    m = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    print(f"saved {m['rows']:,} rows in {m['pages']} pages to {run} ({m['stopped_because']})")
    return 0


def load_list_cmd(args: argparse.Namespace) -> int:
    root = Path(args.root)
    folders = [Path(f) for f in args.runs] or sorted(
        p for p in root.iterdir() if p.is_dir() and not p.name.endswith(".partial")
    )
    with db.connect() as conn:
        db.migrate(conn)
        for folder in folders:
            r = load_list.load_list_run(conn, folder)
            print(f"{r.run_id}: {r.status}  rows={r.rows:,}  upserted={r.upserted:,}")
    return 0


def report_coverage(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        c = load_list.coverage(conn)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"coverage-{datetime.now(TAIPEI).date().isoformat()}"
    (out / f"{name}.json").write_text(
        json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md = load_list.render_coverage(c, f"① 開放資料和 ② 申報網列表的對照（{name[9:]}）")
    (out / f"{name}.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


def fetch_detail_cmd(args: argparse.Namespace) -> int:
    def show(e: dict) -> None:
        print(
            f"{e['food_id']}  {e['status']:<9}  {e['bytes'] / 1e3:8.1f} KB  {e['elapsed_s']:5.1f} s",
            flush=True,
        )

    with db.connect() as conn:
        db.migrate(conn)
        with registry_detail.make_client() as client:
            summary = registry_detail.backfill(
                conn,
                client,
                Path(args.root),
                limit=args.limit,
                pause=args.pause,
                on_item=show,
                ids=args.ids,
            )
    print(summary)
    return 0


def parse_nutrition_cmd(args: argparse.Namespace) -> int:
    print(pipeline.parse_nutrition())
    return 0


def check_rules_cmd(args: argparse.Namespace) -> int:
    date = datetime.now(TAIPEI).date().isoformat()
    counts = pipeline.run_rules(Path(args.root), date)
    print(json.dumps(counts, ensure_ascii=False, indent=2))
    print(f"report: {Path(args.root) / 'reports' / f'rules-{date}.md'}")
    return 0


def eval_nutrition_cmd(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        r = nutrition_eval.evaluate(conn)
    total = {"match": 0, "wrong": 0, "missed": 0}
    print(f"products with a registry nutrient table: {r['products']}")
    for key, v in sorted(r["per_nutrient"].items(), key=lambda kv: -sum(kv[1].values())):
        n = sum(v.values())
        for k in total:
            total[k] += v[k]
        print(
            f"{key:13} n={n:5}  match={v['match'] / n:7.1%}  wrong={v['wrong']}  missed={v['missed']}"
        )
    n = sum(total.values()) or 1
    print(f"all values: {total}  match={total['match'] / n:.2%}")
    for e in r["examples"]:
        print("  ", e)
    return 0


def _tokens(usage: dict) -> str:
    return (
        f"input {usage.get('prompt_tokens', 0):,}  output {usage.get('completion_tokens', 0):,}"
        f"  calls {usage.get('calls', 0)}  (today, UTC: {llm.tokens_used_today():,})"
        + (f"; embedding {usage['embed_tokens']:,}" if usage.get("embed_tokens") else "")
    )


def suggest_cmd(args: argparse.Namespace) -> int:
    """Ask the LLM about open R2/R3 issues; each run then waits for a person."""
    usage: dict = {}
    failed = 0
    with db.connect() as conn, review_flow.checkpointer() as saver:
        db.migrate(conn)
        graph = review_flow.build_graph(conn, saver, usage=usage)
        todo = review_flow.candidates(conn, args.rule, args.limit)
        print(
            f"{len(todo)} issues to suggest for (rule={args.rule or 'R2+R3'}, limit={args.limit})"
        )
        for issue_id in todo:
            try:
                state = review_flow.start(graph, issue_id)
            except (llm.LLMConfigError, llm.LLMBudgetError):
                raise
            except llm.LLMError as exc:
                failed += 1
                print(f"issue {issue_id}: LLM error, skipped: {exc}", flush=True)
                continue
            if state.get("outcome") == "skipped":
                print(f"issue {issue_id}: no longer open, skipped", flush=True)
                continue
            s = review_flow.get_suggestion(conn, state["suggestion_id"])
            print(
                f"{s['food_id']}  issue {issue_id}  {s['ai_output']['kind']:<10}"
                f"  {'BLOCKED' if s['blocked'] else 'ok':<7}"
                f"  tokens {s['prompt_tokens']}+{s['completion_tokens']}",
                flush=True,
            )
    print(f"tokens: {_tokens(usage)}")
    return 1 if failed else 0


def review_cmd(args: argparse.Namespace) -> int:
    with db.connect() as conn, review_flow.checkpointer() as saver:
        db.migrate(conn)
        graph = review_flow.build_graph(conn, saver)
        recovered = review_flow.resume_decided(conn, graph)
        if recovered:
            print(f"finished {recovered} decision(s) saved before an interruption")
        try:
            counts = review.review(conn, graph, rule=args.rule)
        except (KeyboardInterrupt, EOFError):
            counts = None
            print("\n已中斷。做過的決定都存檔了，下次從還沒審的開始。")
        if recovered or (counts and (counts["approved"] or counts["edited"])):
            print("重跑規則，讓寫回的值生效……", flush=True)
            print(json.dumps(rules.run_rules(conn), ensure_ascii=False))
        print()
        print(review.render_summary(review.summary(conn)))
    return 0


def review_summary_cmd(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        db.migrate(conn)
        print(review.render_summary(review.summary(conn)))
    return 0


def eval_llm_cmd(args: argparse.Namespace) -> int:
    def show(food_id: str, wrong: int, calls: int) -> None:
        print(f"{food_id}  wrong cases {wrong}  (calls so far {calls})", flush=True)

    with db.connect() as conn:
        result = llm_eval.run(conn, args.limit, on_product=show)
    print(llm_eval.render(result))
    print(f"cases: {llm_eval.save(result, Path(args.root) / 'reports')}")
    print(f"tokens: {_tokens(result['usage'])}")
    return 0


def eval_search_cmd(args: argparse.Namespace) -> int:
    def show(row: dict) -> None:
        mark = "ok " if row["parse_ok"] else "BAD"
        extra = f"  wrong: {','.join(row['wrong_fields'])}" if row["wrong_fields"] else ""
        print(f"{mark} {row['question']}  results {row['results']}{extra}", flush=True)

    with db.connect() as conn:
        rows, usage = nlsearch_eval.run(conn, args.limit, on_question=show)
    print(nlsearch_eval.render(nlsearch_eval.summary(rows)))
    print(f"rows: {nlsearch_eval.save(rows, Path(args.root))}")
    print(f"tokens: {_tokens(usage)}")
    return 0


def eval_retrieval_run_cmd(args: argparse.Namespace) -> int:
    if (args.limit is None) == (not args.all):
        print("error: give --limit N (start with 5) or --all", file=sys.stderr)
        return 2
    systems = args.systems or list(retrieval_eval.SYSTEMS)
    unknown = sorted(set(systems) - set(retrieval_eval.SYSTEMS))
    if unknown:
        print(f"error: unknown systems {unknown}; choose from {list(retrieval_eval.SYSTEMS)}",
              file=sys.stderr)  # fmt: skip
        return 2
    root = Path(args.root)
    with db.connect() as conn:
        db.migrate(conn)
        embed = embeddings.embedder_or_none(conn)
        if embed is None and {"A", "C", "D", "E"} & set(systems):
            print("error: no product vectors yet; run `petfood embed --all` first", file=sys.stderr)
            return 2
        corpus = retrieval_eval.load_corpus(conn)
        print(f"corpus: {len(corpus.ids):,} products", flush=True)
        indexes = {}
        if {"B", "B2", "C"} & set(systems):
            indexes = retrieval_eval.build_indexes(
                corpus, root, on_step=lambda s: print(f"  {s}", flush=True)
            )

        def show(question: str, results: dict) -> None:
            top = "  ".join(
                f"{s}:{','.join(f for f, _ in r.ranking[:3])}" for s, r in results.items()
            )
            print(f"{question}\n    {top}", flush=True)

        usage = retrieval_eval.run(conn, systems, corpus, indexes, embed, limit=args.limit,
                                   on_question=show)  # fmt: skip
        pairs = len(retrieval_eval.pool(conn))
    print(f"pool: {pairs:,} (question, product) pairs")
    print(f"tokens: {_tokens(usage)}")
    return 0


def eval_retrieval_judge_cmd(args: argparse.Namespace) -> int:
    if (args.limit is None) == (not args.all):
        print("error: give --limit N (start with 5) or --all", file=sys.stderr)
        return 2
    with db.connect() as conn:
        db.migrate(conn)
        zero = retrieval_eval.label_by_rules(conn)
        todo = retrieval_eval.to_judge(conn, args.judge)
        print(f"rule: {zero:,} pairs break a hard condition (grade 0); "
              f"{args.judge} to judge: {len(todo):,}", flush=True)  # fmt: skip

        def show(q: str, f: str, j) -> None:
            print(f"  {j.grade}  {f}  {q}  — {j.reason}", flush=True)

        usage = retrieval_eval.judge(
            conn, None if args.all else args.limit, args.judge, workers=args.workers, on_pair=show
        )
        left = len(retrieval_eval.to_judge(conn, args.judge))
    calls = usage.get("calls", 0)
    per = (
        (usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)) / calls if calls else 0
    )
    price = (
        f"; US${usage['list_price_usd']:.3f} at API list price (the subscription is not billed per call)"
        if "list_price_usd" in usage
        else ""
    )
    print(f"tokens: {_tokens(usage)}; {per:,.0f} per pair{price}; {left:,} pairs left")
    return 0


def eval_retrieval_sample_cmd(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        db.migrate(conn)
        added = retrieval_eval.sample_human(conn, args.per_question)
        done, total = retrieval_eval.task_progress(conn)
    print(f"added {added} pairs; {done}/{total} labeled. Label them at /label "
          "(`uv run petfood serve`).")  # fmt: skip
    return 0


def eval_retrieval_report_cmd(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        text = retrieval_eval.render(retrieval_eval.report(conn))
    print(text)
    print(f"\nreport: {retrieval_eval.save_report(text, Path(args.root))}")
    return 0


def embed_cmd(args: argparse.Namespace) -> int:
    if (args.limit is None) == (not args.all):
        print("error: give --limit N (start with 5) or --all", file=sys.stderr)
        return 2
    with db.connect() as conn:
        db.migrate(conn)
        items = embeddings.pending(conn, None if args.all else args.limit)
        have, total = embeddings.coverage(conn)
        print(f"model {llm.embed_model()}: {have:,}/{total:,} products have a vector; "
              f"embedding {len(items):,} now")  # fmt: skip
        if not items:
            return 0
        chars = sum(len(t) for _, _, t in items)
        print(f"text: {chars:,} characters; cost is printed after the first batch", flush=True)
        usage: dict = {}

        missing = total - have

        def show(done: int, n: int) -> None:
            tokens = usage.get("embed_tokens", 0)
            per = tokens / done
            usd = embeddings.estimate_usd(round(per * missing))
            cost = f"; all {missing:,} missing would cost about US${usd:.2f}" if usd else ""
            print(f"  {done:,}/{n:,}  tokens {tokens:,} ({per:.1f}/product){cost}", flush=True)

        embeddings.build(conn, items, usage=usage, on_batch=show)
        have, total = embeddings.coverage(conn)
    usd = embeddings.estimate_usd(usage.get("embed_tokens", 0))
    print(f"done: {have:,}/{total:,} products have a vector")
    print(f"embedding tokens {usage.get('embed_tokens', 0):,} in {usage.get('embed_calls', 0)} "
          f"calls, about US${usd:.4f}")  # fmt: skip
    return 0


def ask_cmd(args: argparse.Namespace) -> int:
    with db.connect() as conn:
        r = nlsearch.search(conn, args.question, embed=embeddings.embedder_or_none(conn))
    print("條件：" + ("；".join(r["described"]) or "（沒有）"))
    for u in r["conditions"].unsupported:
        print(f"做不到：{u}")
    print(f"符合 {r['total']:,} 筆")
    for row in r["rows"][:10]:
        print(f"  {row['food_id']}  {row['name']}")
        for e in row["evidence"]:
            print(f"      {e}")
    if r["answer"]:
        print(f"\nAI 整理：{r['answer'].summary}")
        for p in r["answer"].picks:
            print(f"  {p.food_id}：{p.reason}（原文：{p.quote}）")
    elif r["answer_problems"]:
        print("\nAI 的說明沒通過檢查：" + "；".join(r["answer_problems"]))
    print(f"tokens: {_tokens(r['usage'])}")
    return 0


def serve_cmd(args: argparse.Namespace) -> int:
    import uvicorn

    from petfood import web

    print(f"open http://{args.host}:{args.port}  (Ctrl+C to stop)", flush=True)
    with db.connect() as conn:
        embedder = embeddings.embedder_or_none(conn)
    print("semantic ranking: " + ("on" if embedder else "off (no embeddings yet)"), flush=True)
    app = web.create_app(embedder=embedder)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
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

    p = sub.add_parser("db-migrate", help="create or update the database schema")
    p.set_defaults(func=db_migrate)

    p = sub.add_parser("load-open", help="load snapshots of source ① into PostgreSQL")
    p.add_argument("snapshots", nargs="*", help="snapshot folders; default: every one under --root")
    p.add_argument("--root", default="data/raw/open")
    p.set_defaults(func=load_open_cmd)

    p = sub.add_parser("fetch-list", help="download source ② (registry list) pages")
    p.add_argument("--out", default="data/raw/list")
    p.add_argument(
        "--incremental",
        action="store_true",
        help="stop at updates older than one day before the newest one loaded",
    )
    p.add_argument("--pause", type=float, default=registry_list.PAUSE_S)
    p.add_argument("--max-pages", type=int)
    p.set_defaults(func=fetch_list_cmd)

    p = sub.add_parser("load-list", help="load source ② runs into PostgreSQL")
    p.add_argument("runs", nargs="*", help="run folders; default: every one under --root")
    p.add_argument("--root", default="data/raw/list")
    p.set_defaults(func=load_list_cmd)

    p = sub.add_parser("report-coverage", help="compare sources ① and ② by food id")
    p.add_argument("--out", default="data/reports")
    p.set_defaults(func=report_coverage)

    p = sub.add_parser(
        "fetch-detail", help="backfill source ③ (weeknights 19-08 and weekends only)"
    )
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--pause", type=float, default=registry_detail.PAUSE_S)
    p.add_argument("--root", default="data", help="data folder for photos and raw files")
    p.add_argument("--ids", nargs="+", help="fetch exactly these food ids again")
    p.set_defaults(func=fetch_detail_cmd)

    p = sub.add_parser("parse-nutrition", help="parse nutrition text of new product versions")
    p.set_defaults(func=parse_nutrition_cmd)

    p = sub.add_parser("check-rules", help="run the rules and update the review queue")
    p.add_argument("--root", default="data")
    p.set_defaults(func=check_rules_cmd)

    p = sub.add_parser("eval-nutrition", help="compare the parser with the registry's tables")
    p.set_defaults(func=eval_nutrition_cmd)

    p = sub.add_parser("suggest", help="ask the LLM for suggestions on R2/R3 issues (costs money)")
    p.add_argument("--limit", type=int, required=True, help="how many issues; start with 5")
    p.add_argument("--rule", choices=["R2", "R3"])
    p.set_defaults(func=suggest_cmd)

    p = sub.add_parser("review", help="review pending suggestions in the terminal")
    p.add_argument("--rule", choices=["R2", "R3"])
    p.set_defaults(func=review_cmd)

    p = sub.add_parser("review-summary", help="decisions and tokens so far")
    p.set_defaults(func=review_summary_cmd)

    p = sub.add_parser("eval-llm", help="score the LLM against the registry's tables (costs money)")
    p.add_argument("--limit", type=int, required=True, help="how many products; start with 5")
    p.add_argument("--root", default="data")
    p.set_defaults(func=eval_llm_cmd)

    p = sub.add_parser("eval-search", help="score natural-language search on the gold questions")
    p.add_argument("--limit", type=int, required=True, help="how many questions; start with 5")
    p.add_argument("--root", default="data")
    p.set_defaults(func=eval_search_cmd)

    p = sub.add_parser("eval-retrieval-run", help="run the retrieval systems on the gold questions")
    p.add_argument("--systems", nargs="+", help=f"default all: {' '.join(retrieval_eval.SYSTEMS)}")
    p.add_argument("--limit", type=int, help="first N questions only; start with 5")
    p.add_argument("--all", action="store_true", help="every gold question (calls paid APIs)")
    p.add_argument("--root", default="data", help="data folder for the keyword indexes")
    p.set_defaults(func=eval_retrieval_run_cmd)

    p = sub.add_parser("eval-retrieval-judge", help="grade pooled pairs: rules, then the LLM")
    p.add_argument("--limit", type=int, help="how many LLM judgments; start with 5")
    p.add_argument("--all", action="store_true")
    p.add_argument(
        "--judge",
        choices=retrieval_eval.LLM_JUDGES,
        default=retrieval_eval.SCORING_JUDGE,
        help="llm:claude runs `claude -p` (Claude Code); llm:openai uses the OpenAI API",
    )
    p.add_argument("--workers", type=int, default=1, help="calls at a time")
    p.set_defaults(func=eval_retrieval_judge_cmd)

    p = sub.add_parser("eval-retrieval-sample", help="pick the pairs to label by hand on /label")
    p.add_argument("--per-question", type=int, default=retrieval_eval.HUMAN_PER_QUESTION)
    p.set_defaults(func=eval_retrieval_sample_cmd)

    p = sub.add_parser("eval-retrieval-report", help="scores, significance and agreement")
    p.add_argument("--root", default="data")
    p.set_defaults(func=eval_retrieval_report_cmd)

    p = sub.add_parser(
        "embed", help="embed products for the fuzzy part of a question (costs money)"
    )
    p.add_argument("--limit", type=int, help="how many products; start with 5")
    p.add_argument("--all", action="store_true", help="every product still missing a vector")
    p.set_defaults(func=embed_cmd)

    p = sub.add_parser("ask", help="natural-language search in the terminal (calls the LLM)")
    p.add_argument("question")
    p.set_defaults(func=ask_cmd)

    p = sub.add_parser("serve", help="run the local product prototype (search and product pages)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=serve_cmd)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except llm.LLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (open_data.FetchError, load_open.LoadError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
