"""The suggest -> human review -> write back flow, as a LangGraph graph.

    START -> propose -> human (interrupt) -> write_back -> END
                    \\                    \\-> END (rejected: nothing written)
                     \\-> END (issue no longer open)

LangGraph only runs the flow and keeps each run paused in PostgreSQL (schema
`langgraph`) while it waits for a person; one run (thread) per suggestion. The
database is the source of truth for decisions:

1. `propose` asks the LLM, checks the suggestion, stores it in `review.suggestion`.
2. `human` pauses with `interrupt()`. The review command saves the person's decision
   in `review.suggestion` and `review.decision` first, in one transaction, and only
   then resumes the run. A crash in between loses nothing: `resume_decided` finishes
   such runs later.
3. `write_back` re-reads the decision and refuses to write anything that is not
   approved or edited. Writing is one transaction and happens once (`written_at`).
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from typing import TypedDict

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from petfood import db, llm, suggest

CHECKPOINT_SCHEMA = "langgraph"


class FlowState(TypedDict, total=False):
    issue_id: int
    suggestion_id: int
    outcome: str  # skipped, written, rejected


class NotApproved(RuntimeError):
    """write_back reached for a suggestion nobody approved: a bug, never written."""


# ── database ─────────────────────────────


def load_issue(conn: psycopg.Connection, issue_id: int) -> dict | None:
    """An open R2/R3 issue with its product's current version, text and nutrients."""
    row = conn.execute(
        """
        SELECT i.issue_id, i.food_id, i.rule_id, i.field, i.message, pv.version_id,
               pv.record ->> 'fnut', pv.record ->> 'fitem', i.evidence
          FROM review.issue i
          JOIN core.product_version pv ON pv.food_id = i.food_id AND pv.is_current
         WHERE i.issue_id = %s AND i.status = 'open' AND i.rule_id = ANY(%s)
        """,
        (issue_id, list(suggest.RULES)),
    ).fetchone()
    if row is None:
        return None
    keys = ("issue_id", "food_id", "rule_id", "field", "message", "version_id", "text",
            "item_type", "evidence")  # fmt: skip
    issue = dict(zip(keys, row, strict=True))
    issue["current"] = current_nutrients(conn, issue["food_id"])
    issue["involved"] = involved(issue)
    return issue


def involved(issue: dict) -> set[str] | None:
    """The nutrients an R3 issue is about: its field, or the ones in the sum."""
    if issue["rule_id"] != "R3":
        return None
    if issue["field"] == "nutrition_sum":
        return set(issue["evidence"].get("values", {}))
    return {issue["field"]}


def check_issue(s: suggest.Suggestion, issue: dict) -> list[str]:
    return suggest.check(
        s, issue["rule_id"], issue["field"], issue["text"] or "", issue["item_type"],
        issue["current"], issue["involved"],
    )  # fmt: skip


def recheck_pending(conn: psycopg.Connection) -> int:
    """Run today's checks again on pending suggestions (no LLM call): the checks or the
    product's other values may have changed since. Returns how many changed."""
    changed = 0
    for suggestion_id, issue_id, ai_output, blocked, old in conn.execute(
        "SELECT suggestion_id, issue_id, ai_output, blocked, block_reasons"
        " FROM review.suggestion WHERE status = 'pending' ORDER BY suggestion_id"
    ).fetchall():
        issue = load_issue(conn, issue_id)
        if issue is None:
            continue
        reasons = check_issue(suggest.Suggestion.model_validate(ai_output), issue)
        if reasons != old:
            conn.execute(
                "UPDATE review.suggestion SET blocked = %s, block_reasons = %s"
                " WHERE suggestion_id = %s",
                (bool(reasons), Jsonb(reasons), suggestion_id),
            )
            changed += 1
    return changed


def current_nutrients(conn: psycopg.Connection, food_id: str) -> dict[str, tuple]:
    return {
        k: (p, b, r)
        for k, p, b, r in conn.execute(
            "SELECT nutrient, per_100g::float, bound, raw FROM core.product_nutrient"
            " WHERE food_id = %s",
            (food_id,),
        )
    }


def candidates(conn: psycopg.Connection, rule: str | None, limit: int) -> list[int]:
    """Open R2/R3 issues with no suggestion yet for the product's current version.

    Rejected suggestions count: a person said no, so the same version is not asked again.
    Ordered by a hash of the food id: a fixed sample that is spread over the whole set.
    """
    rules = [rule] if rule else list(suggest.RULES)
    return [
        r[0]
        for r in conn.execute(
            """
            SELECT i.issue_id FROM review.issue i
              JOIN core.product_version pv ON pv.food_id = i.food_id AND pv.is_current
             WHERE i.status = 'open' AND i.rule_id = ANY(%s)
               AND NOT EXISTS (SELECT 1 FROM review.suggestion s
                                WHERE s.issue_id = i.issue_id AND s.version_id = pv.version_id)
             ORDER BY md5(i.food_id || i.field), i.issue_id
             LIMIT %s
            """,
            (rules, limit),
        )
    ]


def get_suggestion(conn: psycopg.Connection, suggestion_id: int) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    return cur.execute(
        "SELECT * FROM review.suggestion WHERE suggestion_id = %s", (suggestion_id,)
    ).fetchone()


def save_decision(
    conn: psycopg.Connection,
    suggestion_id: int,
    action: str,
    reviewer: str,
    final_output: dict | None = None,
    note: str | None = None,
) -> None:
    """Record a person's decision: the suggestion row and the audit log, together."""
    if action not in ("approved", "edited", "rejected"):
        raise ValueError(f"unknown action {action!r}")
    if action == "rejected" and not (note or "").strip():
        raise ValueError("退回一定要寫理由")
    with conn.transaction():
        row = conn.execute(
            "SELECT status, blocked, ai_output FROM review.suggestion"
            " WHERE suggestion_id = %s FOR UPDATE",
            (suggestion_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"suggestion {suggestion_id} does not exist")
        status, blocked, ai_output = row
        if status != "pending":
            raise ValueError(f"suggestion {suggestion_id} was already decided: {status}")
        if action == "approved":
            if blocked:
                raise ValueError("被擋下的建議不能原樣核准，只能修改或退回")
            final_output = ai_output
        if action == "edited" and final_output is None:
            raise ValueError("修改一定要有修改後的內容")
        final = Jsonb(final_output) if action != "rejected" else None
        conn.execute(
            """
            UPDATE review.suggestion
               SET status = %s, final_output = %s, note = %s, reviewer = %s, reviewed_at = now()
             WHERE suggestion_id = %s
            """,
            (action, final, note, reviewer, suggestion_id),
        )
        conn.execute(
            "INSERT INTO review.decision (suggestion_id, action, final_output, note, reviewer)"
            " VALUES (%s, %s, %s, %s, %s)",
            (suggestion_id, action, final, note, reviewer),
        )


def write_back(conn: psycopg.Connection, suggestion_id: int) -> bool:
    """Write an approved suggestion into core. Returns False if it was already written."""
    with conn.transaction():
        row = conn.execute(
            "SELECT status, final_output, version_id, food_id, written_at"
            " FROM review.suggestion WHERE suggestion_id = %s FOR UPDATE",
            (suggestion_id,),
        ).fetchone()
        status, final, version_id, food_id, written_at = row
        if status not in ("approved", "edited"):
            raise NotApproved(f"suggestion {suggestion_id} is {status}: nothing is written back")
        if written_at is not None:
            return False
        s = suggest.Suggestion.model_validate(final)
        conn.execute(
            "INSERT INTO core.nutrition_curation (version_id, suggestion_id, food_id, kind)"
            " VALUES (%s, %s, %s, %s)",
            (version_id, suggestion_id, food_id, s.kind),
        )
        rows = []
        if s.kind == "extract":
            for key, n in suggest.chosen(s).items():
                rows.append(
                    (key, n.value, n.unit, n.bound, n.basis, n.serving_g, n.per_100g, n.raw, False)
                )
        elif s.kind == "unreliable":
            rows = [(k, None, None, None, None, None, None, s.quote, True) for k in s.unreliable]
        for r in rows:
            conn.execute(
                """
                INSERT INTO core.nutrient_curated (nutrient, value, unit, bound, basis, serving_g,
                       per_100g, raw, unreliable, version_id, suggestion_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (version_id, nutrient) DO UPDATE SET
                    value = excluded.value, unit = excluded.unit, bound = excluded.bound,
                    basis = excluded.basis, serving_g = excluded.serving_g,
                    per_100g = excluded.per_100g, raw = excluded.raw,
                    unreliable = excluded.unreliable, suggestion_id = excluded.suggestion_id
                """,
                (*r, version_id, suggestion_id),
            )
        conn.execute(
            "UPDATE review.suggestion SET written_at = now() WHERE suggestion_id = %s",
            (suggestion_id,),
        )
    return True


# ── the graph ─────────────────────────────


def build_graph(conn: psycopg.Connection, checkpointer, usage: dict | None = None):
    """The flow, bound to a database connection. `usage` collects the LLM's tokens."""

    def propose(state: FlowState, config) -> FlowState:
        issue = load_issue(conn, state["issue_id"])
        if issue is None:
            return {"outcome": "skipped"}
        existing = conn.execute(
            "SELECT suggestion_id FROM review.suggestion WHERE issue_id = %s AND version_id = %s",
            (issue["issue_id"], issue["version_id"]),
        ).fetchone()
        if existing:  # a rerun of this node after a crash: never ask (and pay) twice
            return {"suggestion_id": existing[0]}
        spent: dict = {}
        s = suggest.ask(issue["text"] or "", issue["item_type"], issue, usage=spent)
        reasons = check_issue(s, issue)
        if usage is not None:
            for k, v in spent.items():
                usage[k] = usage.get(k, 0) + v
        (suggestion_id,) = conn.execute(
            """
            INSERT INTO review.suggestion (issue_id, version_id, food_id, thread_id, ai_output,
                   blocked, block_reasons, model, prompt_tokens, completion_tokens)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING suggestion_id
            """,
            (
                issue["issue_id"],
                issue["version_id"],
                issue["food_id"],
                config["configurable"]["thread_id"],
                Jsonb(s.model_dump()),
                bool(reasons),
                Jsonb(reasons),
                llm.model_name(),
                spent.get("prompt_tokens"),
                spent.get("completion_tokens"),
            ),
        ).fetchone()
        return {"suggestion_id": suggestion_id}

    def human(state: FlowState) -> FlowState:
        resumed = interrupt({"suggestion_id": state["suggestion_id"]})
        if resumed.get("suggestion_id") != state["suggestion_id"]:
            raise ValueError(f"resumed with {resumed}, expected {state['suggestion_id']}")
        status = get_suggestion(conn, state["suggestion_id"])["status"]
        if status == "pending":
            raise RuntimeError("決定還沒存檔就恢復流程：先存決定，再恢復")
        return {"outcome": status}

    def write(state: FlowState) -> FlowState:
        write_back(conn, state["suggestion_id"])
        return {"outcome": "written"}

    def after_propose(state: FlowState) -> str:
        return END if state.get("outcome") == "skipped" else "human"

    def after_human(state: FlowState) -> str:
        return "write_back" if state["outcome"] in ("approved", "edited") else END

    g = StateGraph(FlowState)
    g.add_node("propose", propose)
    g.add_node("human", human)
    g.add_node("write_back", write)
    g.add_edge(START, "propose")
    g.add_conditional_edges("propose", after_propose, ["human", END])
    g.add_conditional_edges("human", after_human, ["write_back", END])
    g.add_edge("write_back", END)
    return g.compile(checkpointer=checkpointer)


@contextmanager
def checkpointer(conninfo: str | None = None):
    """A PostgresSaver whose tables live in the `langgraph` schema."""
    target = conninfo or db.dsn()
    with psycopg.connect(target, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA IF NOT EXISTS {CHECKPOINT_SCHEMA}")
    with psycopg.connect(
        target,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
        options=f"-c search_path={CHECKPOINT_SCHEMA}",
    ) as c:
        saver = PostgresSaver(c)
        saver.setup()
        yield saver


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def start(graph, issue_id: int) -> dict:
    """Run the flow for one issue up to the human pause. Returns the state."""
    thread_id = f"issue-{issue_id}-{uuid.uuid4().hex[:12]}"
    return graph.invoke({"issue_id": issue_id}, _config(thread_id))


def resume(graph, thread_id: str, suggestion_id: int) -> dict:
    """Continue a paused run after its decision was saved."""
    return graph.invoke(Command(resume={"suggestion_id": suggestion_id}), _config(thread_id))


def resume_decided(conn: psycopg.Connection, graph) -> int:
    """Finish runs whose decision was saved but never resumed (e.g. a crash in between)."""
    rows = conn.execute(
        "SELECT suggestion_id, thread_id FROM review.suggestion"
        " WHERE status IN ('approved', 'edited') AND written_at IS NULL ORDER BY suggestion_id"
    ).fetchall()
    for suggestion_id, thread_id in rows:
        if graph.get_state(_config(thread_id)).next:
            resume(graph, thread_id, suggestion_id)
        else:  # the run is gone or finished without writing: write from the decision
            write_back(conn, suggestion_id)
    return len(rows)
