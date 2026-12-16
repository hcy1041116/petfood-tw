"""Terminal review (MVP): go through pending suggestions one by one.

Decisions live in PostgreSQL: the model's suggestion (ai_output) and the version a
person approved (final_output) are both kept, a rejection needs a reason, an edit that
ends up equal to the suggestion counts as approved (so the edit rate is not inflated), and every decision
is saved the moment it is made. The person decides; nothing here decides for them.
"""

from __future__ import annotations

import getpass
import json
import os
import subprocess
import tempfile
from collections.abc import Callable

import psycopg
from pydantic import ValidationError

from petfood import review_flow, suggest

SKIP, QUIT = "skip", "quit"  # this session's moves only; never stored
MENU = "[a] 核准  [e] 修改  [r] 退回  [s] 跳過  [q] 離開："
TEXT_LIMIT = 600


def pending(conn: psycopg.Connection, rule: str | None = None) -> list[int]:
    """Pending suggestions whose product version is still current, oldest first."""
    rules = [rule] if rule else list(suggest.RULES)
    return [
        r[0]
        for r in conn.execute(
            """
            SELECT s.suggestion_id FROM review.suggestion s
              JOIN review.issue i USING (issue_id)
              JOIN core.product_version pv ON pv.version_id = s.version_id AND pv.is_current
             WHERE s.status = 'pending' AND i.rule_id = ANY(%s)
             ORDER BY s.suggestion_id
            """,
            (rules,),
        )
    ]


def render(conn: psycopg.Connection, suggestion_id: int) -> str:
    s = review_flow.get_suggestion(conn, suggestion_id)
    rule_id, message = conn.execute(
        "SELECT rule_id, message FROM review.issue WHERE issue_id = %s", (s["issue_id"],)
    ).fetchone()
    text, item_type = conn.execute(
        "SELECT record ->> 'fnut', record ->> 'fitem' FROM core.product_version"
        " WHERE version_id = %s",
        (s["version_id"],),
    ).fetchone()
    text = text or ""
    shown = text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + f"…（共 {len(text)} 字）"
    lines = [
        f"{s['food_id']}  {item_type or ''}  {rule_id}：{message}",
        "原文：",
        *("  " + line for line in shown.splitlines()),
        "",
        describe(suggest.Suggestion.model_validate(s["ai_output"])),
    ]
    if s["blocked"]:
        lines.append("⚠ 檢查沒過，不能原樣核准：")
        lines += [f"  - {r}" for r in s["block_reasons"]]
    else:
        lines.append("✓ 檢查通過")
    return "\n".join(lines)


def describe(s: suggest.Suggestion) -> str:
    label = {"extract": "讀到數值", "no_value": "原文沒有數值", "unreliable": "原文本身矛盾"}
    lines = [f"AI 建議：{label[s.kind]}。{s.reason}"]
    for n in suggest.to_nutrients(s):
        per100 = f"每 100 g = {n.per_100g:g}" if n.per_100g is not None else "無法換算"
        lines.append(
            f"  {n.key:<12} {n.value:g} {n.unit} {n.bound or ''} {n.basis}"
            f"{f' ({n.serving_g:g} g)' if n.serving_g else ''}  → {per100}  「{n.raw}」"
        )
    if s.kind == "unreliable":
        lines.append(f"  不可信：{'、'.join(s.unreliable)}  「{s.quote}」")
    return "\n".join(lines)


def edit_in_editor(initial: str) -> str:
    """Open $EDITOR (default nano) on the suggestion as JSON; return what was saved."""
    with tempfile.NamedTemporaryFile("w+", suffix=".json", encoding="utf-8", delete=False) as f:
        f.write(initial)
        path = f.name
    try:
        subprocess.run([os.environ.get("EDITOR", "nano"), path], check=False)
        with open(path, encoding="utf-8") as f:
            return f.read()
    finally:
        os.unlink(path)


def _decide(
    conn: psycopg.Connection,
    suggestion_id: int,
    ask_human: Callable[[str], str],
    edit: Callable[[str], str],
    show: Callable[[str], None],
) -> tuple[str, dict | None, str | None]:
    """Ask until there is a valid choice: (action, final_output, note)."""
    s = review_flow.get_suggestion(conn, suggestion_id)
    while True:
        key = ask_human(MENU).strip().lower()
        if key == "a":
            if s["blocked"]:
                show("這筆檢查沒過，不能原樣核准；請修改（e）或退回（r）。")
                continue
            return "approved", None, None
        if key == "e":
            original = json.dumps(s["ai_output"], ensure_ascii=False, indent=2)
            text = edit(original)
            if not text.strip() or text.strip() == original.strip():
                show("沒有修改。")
                continue
            try:
                new = suggest.Suggestion.model_validate_json(text)
            except ValidationError as e:
                show(f"格式不對，沒有存：{e.errors()[0]['loc']} {e.errors()[0]['msg']}")
                continue
            if new.model_dump() == s["ai_output"]:
                return "approved", None, None  # edited back to the suggestion: approved
            issue = review_flow.load_issue(conn, s["issue_id"])
            if issue is None:
                show("這個問題已經不是待審狀態，跳過。")
                return SKIP, None, None
            reasons = review_flow.check_issue(new, issue)
            if reasons:
                show("修改後的內容檢查沒過，沒有存：\n" + "\n".join(f"  - {r}" for r in reasons))
                continue
            return "edited", new.model_dump(), None
        if key == "r":
            reason = ask_human("退回理由（之後拿來改 prompt；直接按 Enter 取消）：").strip()
            if not reason:
                continue
            return "rejected", None, reason
        if key == "s":
            return SKIP, None, None
        if key == "q":
            return QUIT, None, None


def review(
    conn: psycopg.Connection,
    graph,
    rule: str | None = None,
    ask_human: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
    edit: Callable[[str], str] = edit_in_editor,
    reviewer: str | None = None,
) -> dict[str, int]:
    """Review pending suggestions; returns how many were approved, edited, rejected.

    Each decision is saved before the paused LangGraph run is resumed, so quitting,
    Ctrl+C or a crash never loses a decision. Skipped ones stay pending.
    """
    who = reviewer or getpass.getuser()
    rechecked = review_flow.recheck_pending(conn)
    if rechecked:
        show(f"用目前的檢查重新檢查待審建議：{rechecked} 筆結果改變")
    todo = pending(conn, rule)
    show(f"待審 {len(todo)} 筆")
    counts = {"approved": 0, "edited": 0, "rejected": 0}
    for n, suggestion_id in enumerate(todo, 1):
        show(f"\n── {n}/{len(todo)}  suggestion {suggestion_id}")
        show(render(conn, suggestion_id))
        action, final, note = _decide(conn, suggestion_id, ask_human, edit, show)
        if action == QUIT:
            break
        if action == SKIP:
            continue
        review_flow.save_decision(conn, suggestion_id, action, who, final, note)
        counts[action] += 1
        thread_id = review_flow.get_suggestion(conn, suggestion_id)["thread_id"]
        review_flow.resume(graph, thread_id, suggestion_id)
    return counts


def summary(conn: psycopg.Connection) -> dict:
    """Suggestions per rule, kind and status, and how many the model got right as is."""
    rows = conn.execute(
        """
        SELECT i.rule_id, s.ai_output ->> 'kind', s.blocked, s.status, count(*),
               count(*) FILTER (WHERE s.written_at IS NOT NULL),
               sum(s.prompt_tokens), sum(s.completion_tokens)
          FROM review.suggestion s JOIN review.issue i USING (issue_id)
         GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4
        """
    ).fetchall()
    return {
        "groups": [
            {
                "rule": r[0],
                "kind": r[1],
                "blocked": r[2],
                "status": r[3],
                "count": r[4],
                "written": r[5],
                "prompt_tokens": r[6] or 0,
                "completion_tokens": r[7] or 0,
            }
            for r in rows
        ]
    }


def render_summary(s: dict) -> str:
    total: dict[str, int] = {}
    for g in s["groups"]:
        total[g["status"]] = total.get(g["status"], 0) + g["count"]
    lines = [
        "| 規則 | 建議類型 | 檢查 | 狀態 | 筆數 | 已寫回 |",
        "|---|---|---|---|---:|---:|",
    ]
    for g in s["groups"]:
        lines.append(
            f"| {g['rule']} | {g['kind']} | {'擋下' if g['blocked'] else '通過'} | {g['status']} "
            f"| {g['count']} | {g['written']} |"
        )
    done = sum(total.get(k, 0) for k in ("approved", "edited", "rejected"))
    line = (
        f"待審 {total.get('pending', 0)}、核准 {total.get('approved', 0)}、"
        f"修改 {total.get('edited', 0)}、退回 {total.get('rejected', 0)}"
    )
    if done:
        line += f"（已審的 {done} 筆裡，AI 原樣通過 {total.get('approved', 0) / done:.0%}）"
    tokens = sum(g["prompt_tokens"] + g["completion_tokens"] for g in s["groups"])
    return "\n".join([*lines, "", line, f"建議共用了 {tokens:,} token"])
