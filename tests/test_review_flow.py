"""The suggest -> review -> write back flow on a real test database, with a fake LLM.

LangGraph's checkpoints live in the same test database (schema `langgraph`), so a
"crash" can be simulated by building a new graph and picking the run up again.
"""

import json

import psycopg
import pytest

from petfood import review, review_flow
from petfood.rules import run_rules
from tests.conftest import TEST_DSN
from tests.test_load_open import product
from tests.test_rules import open_issues, setup
from tests.test_suggest import SIDE_BY_SIDE

EXTRACT = {
    "kind": "extract",
    "values": [
        {"nutrient": "protein", "value": 38.6, "unit": "g", "basis": "per_100g",
         "quote": "每100公克38.6克"},
        {"nutrient": "fat", "value": 15.4, "unit": "g", "basis": "per_100g",
         "quote": "每100公克15.4克"},
    ],
    "reason": "每100公克那一欄",
}  # fmt: skip
OVER_TEXT = "每100公克\n蛋白質           109.1  g\n脂肪 9 g"
UNRELIABLE = {
    "kind": "unreliable",
    "unreliable": ["protein"],
    "quote": "蛋白質           109.1  g",
    "reason": "每 100 公克不可能有 109.1 公克蛋白質",
}
WRONG_QUOTE = {**EXTRACT, "values": [{**EXTRACT["values"][0], "quote": "蛋白質38.6%"}]}


def reply(d):
    return json.dumps(d, ensure_ascii=False)


@pytest.fixture
def saver(conn):
    with review_flow.checkpointer(TEST_DSN) as s:
        yield s


@pytest.fixture
def graph(conn, saver):
    return review_flow.build_graph(conn, saver)


def with_issues(conn, tmp_path, *products):
    setup(conn, tmp_path, list(products))
    run_rules(conn)


def answers(*keys):
    keys = list(keys)
    return lambda prompt: keys.pop(0)


def silent(_):
    pass


def suggest_all(conn, graph, rule=None):
    return [review_flow.start(graph, i) for i in review_flow.candidates(conn, rule, 10)]


def nutrients(conn, food_id):
    return conn.execute(
        "SELECT nutrient, per_100g::float, source FROM core.product_nutrient"
        " WHERE food_id = %s ORDER BY 1",
        (food_id,),
    ).fetchall()


def test_suggestion_waits_for_a_person_and_writes_nothing(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))

    (state,) = suggest_all(conn, graph)

    s = review_flow.get_suggestion(conn, state["suggestion_id"])
    assert (s["status"], s["blocked"], s["model"]) == ("pending", False, "fake-model")
    assert s["prompt_tokens"] == 10
    assert graph.get_state({"configurable": {"thread_id": s["thread_id"]}}).next == ("human",)
    assert nutrients(conn, "F1") == []


def test_approve_writes_back_and_the_rules_close_the_issue(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    suggest_all(conn, graph)

    counts = review.review(conn, graph, ask_human=answers("a"), show=silent, reviewer="tester")

    assert counts == {"approved": 1, "edited": 0, "rejected": 0}
    assert nutrients(conn, "F1") == [("fat", 15.4, "curated"), ("protein", 38.6, "curated")]
    s = conn.execute(
        "SELECT status, reviewer, written_at IS NOT NULL, final_output = ai_output"
        " FROM review.suggestion"
    ).fetchone()
    assert s == ("approved", "tester", True, True)
    assert conn.execute("SELECT action, reviewer FROM review.decision").fetchall() == [
        ("approved", "tester")
    ]
    assert open_issues(conn, "R2") == [("F1", "R2", "nutrition_text", "warn")]
    run_rules(conn)
    assert open_issues(conn, "R2") == []


def test_reject_needs_a_reason_and_writes_nothing(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    suggest_all(conn, graph)
    asked = []

    def human(prompt):
        asked.append(prompt)
        return ["r", "", "r", "脂肪讀錯欄"][len(asked) - 1]

    counts = review.review(conn, graph, ask_human=human, show=silent, reviewer="tester")

    assert counts["rejected"] == 1
    assert len(asked) == 4  # an empty reason went back to the menu
    assert conn.execute("SELECT status, note FROM review.suggestion").fetchone() == (
        "rejected",
        "脂肪讀錯欄",
    )
    assert nutrients(conn, "F1") == []
    # a rejected version is not sent to the LLM again
    assert review_flow.candidates(conn, None, 10) == []


def test_blocked_suggestion_cannot_be_approved_as_is(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(WRONG_QUOTE))
    (state,) = suggest_all(conn, graph)
    shown = []
    with pytest.raises(ValueError, match="被擋下的建議不能原樣核准"):
        review_flow.save_decision(conn, state["suggestion_id"], "approved", "x")

    review.review(conn, graph, ask_human=answers("a", "r", "引用不對"), show=shown.append)

    s = review_flow.get_suggestion(conn, state["suggestion_id"])
    assert s["blocked"] is True
    assert s["block_reasons"] == ["protein：引用的原文找不到：「蛋白質38.6%」"]
    assert any("不能原樣核准" in line for line in shown)
    assert s["status"] == "rejected"


def test_an_edit_is_checked_and_stored_next_to_the_ai_output(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(WRONG_QUOTE))
    suggest_all(conn, graph)
    bad_edit = {**EXTRACT, "values": [{**EXTRACT["values"][0], "value": 99.0}]}
    edits = [reply(bad_edit), reply(EXTRACT)]

    counts = review.review(
        conn, graph, ask_human=answers("e", "e"), edit=lambda _: edits.pop(0), show=silent
    )

    assert counts["edited"] == 1
    status, ai, final = conn.execute(
        "SELECT status, ai_output, final_output FROM review.suggestion"
    ).fetchone()
    assert status == "edited"
    assert ai["values"][0]["quote"] == "蛋白質38.6%"  # the model's answer is kept
    assert final["values"][0]["quote"] == "每100公克38.6克"
    assert nutrients(conn, "F1") == [("fat", 15.4, "curated"), ("protein", 38.6, "curated")]


def test_an_edit_back_to_the_suggestion_counts_as_approved(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    suggest_all(conn, graph)

    counts = review.review(
        conn, graph, ask_human=answers("e"), edit=lambda _: reply(EXTRACT), show=silent
    )

    assert counts == {"approved": 1, "edited": 0, "rejected": 0}


def test_r3_unreliable_hides_the_impossible_value(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=OVER_TEXT))
    assert open_issues(conn, "R3") == [("F1", "R3", "protein", "error")]
    fake_llm(reply(UNRELIABLE))
    suggest_all(conn, graph, "R3")

    review.review(conn, graph, ask_human=answers("a"), show=silent)
    run_rules(conn)

    assert nutrients(conn, "F1") == [("fat", 9.0, "parser"), ("protein", None, "curated")]
    assert open_issues(conn, "R3") == []


def test_no_value_closes_r2_without_any_number(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut="蛋白質\t\t公克(g)\r\n脂肪\t\t公克(g)"))
    fake_llm(reply({"kind": "no_value", "reason": "數值格是空的"}))
    suggest_all(conn, graph)

    review.review(conn, graph, ask_human=answers("a"), show=silent)
    run_rules(conn)

    assert nutrients(conn, "F1") == []
    assert open_issues(conn, "R2") == []


def test_each_decision_is_saved_before_quitting(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE), product("F2", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT), reply(EXTRACT))
    suggest_all(conn, graph)

    review.review(conn, graph, ask_human=answers("a", "q"), show=silent)

    statuses = sorted(r[0] for r in conn.execute("SELECT status FROM review.suggestion"))
    assert statuses == ["approved", "pending"]


def test_a_decision_saved_before_a_crash_is_written_by_the_next_run(
    conn, saver, fake_llm, tmp_path
):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    first = review_flow.build_graph(conn, saver)
    (state,) = suggest_all(conn, first)
    review_flow.save_decision(conn, state["suggestion_id"], "approved", "tester")
    # ... the process dies here, before the run is resumed

    again = review_flow.build_graph(conn, saver)
    assert review_flow.resume_decided(conn, again) == 1

    assert nutrients(conn, "F1") == [("fat", 15.4, "curated"), ("protein", 38.6, "curated")]
    s = review_flow.get_suggestion(conn, state["suggestion_id"])
    assert again.get_state({"configurable": {"thread_id": s["thread_id"]}}).next == ()


def test_write_back_refuses_anything_not_approved(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    (state,) = suggest_all(conn, graph)

    with pytest.raises(review_flow.NotApproved, match="pending"):
        review_flow.write_back(conn, state["suggestion_id"])
    assert nutrients(conn, "F1") == []


def test_resuming_without_a_saved_decision_fails_loudly(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    (state,) = suggest_all(conn, graph)
    s = review_flow.get_suggestion(conn, state["suggestion_id"])

    with pytest.raises(RuntimeError, match="決定還沒存檔"):
        review_flow.resume(graph, s["thread_id"], s["suggestion_id"])
    assert nutrients(conn, "F1") == []


def test_a_rerun_of_propose_does_not_ask_the_llm_again(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    client = fake_llm(reply(EXTRACT))
    (issue_id,) = review_flow.candidates(conn, None, 10)

    first = review_flow.start(graph, issue_id)
    second = review_flow.start(graph, issue_id)  # e.g. after a crash before the checkpoint

    assert first["suggestion_id"] == second["suggestion_id"]
    assert len(client.calls) == 1


def test_summary_counts_decisions_and_tokens(conn, graph, fake_llm, tmp_path):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE), product("F2", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT), reply(EXTRACT))
    suggest_all(conn, graph)
    review.review(conn, graph, ask_human=answers("a", "r", "不要"), show=silent)

    text = review.render_summary(review.summary(conn))

    assert "核准 1、修改 0、退回 1（已審的 2 筆裡，AI 原樣通過 50%）" in text
    assert "| R2 | extract | 通過 | approved | 1 | 1 |" in text


def test_a_rejection_without_a_reason_is_refused_by_code_and_database(
    conn, graph, fake_llm, tmp_path
):
    with_issues(conn, tmp_path, product("F1", fnut=SIDE_BY_SIDE))
    fake_llm(reply(EXTRACT))
    (state,) = suggest_all(conn, graph)

    with pytest.raises(ValueError, match="退回一定要寫理由"):
        review_flow.save_decision(conn, state["suggestion_id"], "rejected", "tester", note="  ")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "UPDATE review.suggestion SET status = 'rejected', note = ' ' WHERE suggestion_id = %s",
            (state["suggestion_id"],),
        )
    assert conn.execute("SELECT count(*) FROM review.decision").fetchone() == (0,)


def test_pending_suggestions_are_checked_again_with_todays_checks(conn, graph, fake_llm, tmp_path):
    text = "每100公克\n蛋白質 60 g\n脂肪 50 g\n鈉 30 mg"
    with_issues(conn, tmp_path, product("F1", fnut=text))
    too_wide = {"kind": "unreliable", "unreliable": ["protein", "fat", "sodium"],
                "quote": "蛋白質 60 g", "reason": "加總超過"}  # fmt: skip
    fake_llm(reply(too_wide))
    (state,) = suggest_all(conn, graph, "R3")
    sid = state["suggestion_id"]
    assert review_flow.get_suggestion(conn, sid)["block_reasons"] == [
        "標成不可信的營養素跟這個問題無關：sodium"
    ]
    # stored by an older version of the checks that let it through
    conn.execute(
        "UPDATE review.suggestion SET blocked = false, block_reasons = '[]' WHERE suggestion_id = %s",
        (sid,),
    )

    assert review_flow.recheck_pending(conn) == 1
    assert review_flow.get_suggestion(conn, sid)["blocked"] is True
    assert review_flow.recheck_pending(conn) == 0
