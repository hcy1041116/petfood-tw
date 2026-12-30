"""`claude -p` as a judge, with the command line faked: what is sent, what counts as
an answer, and that a failure is loud."""

import json
import subprocess
from typing import Literal

import pytest
from pydantic import BaseModel

from petfood import claude_cli, llm


class Grade(BaseModel):
    grade: Literal[0, 1, 2]
    reason: str


def reply(structured=None, is_error=False, code=0, **extra):
    body = {
        "type": "result",
        "subtype": "error_during_execution" if is_error else "success",
        "is_error": is_error,
        "result": "oops" if is_error else json.dumps(structured),
        "total_cost_usd": 0.01,
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": 100,
                  "cache_read_input_tokens": 1900, "output_tokens": 50},
        **extra,
    }  # fmt: skip
    if structured is not None:
        body["structured_output"] = structured
    return subprocess.CompletedProcess([], code, json.dumps(body), "")


class FakeCli:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, cmd, prompt):
        self.calls.append((cmd, prompt))
        out = self.outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out


@pytest.fixture(autouse=True)
def usage_log(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "USAGE_LOG_PATH", tmp_path / "llm_usage.jsonl")


def ask(cli, usage=None):
    return claude_cli.ask_json("飼主的話：…", Grade, system="評分員", usage=usage, run=cli,
                               wait=lambda s: None)  # fmt: skip


def test_the_call_has_no_tools_servers_settings_or_saved_session():
    cmd = claude_cli.command("評分員", Grade.model_json_schema(), "claude-sonnet-5-6")
    value = {cmd[i]: cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i].startswith("--")}

    assert cmd[:2] == ["claude", "-p"]
    assert value["--tools"] == "" and value["--setting-sources"] == ""
    assert value["--system-prompt"] == "評分員" and value["--output-format"] == "json"
    assert {"--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"} <= set(
        cmd
    )
    assert json.loads(value["--json-schema"])["required"] == ["grade", "reason"]


def test_an_answer_is_parsed_and_its_tokens_are_counted_and_logged():
    cli = FakeCli(reply({"grade": 2, "reason": "原料沒有魚"}))
    usage: dict = {}

    got = ask(cli, usage)

    assert got == Grade(grade=2, reason="原料沒有魚")
    assert cli.calls[0][1] == "飼主的話：…"  # the prompt goes in on stdin
    assert usage == {"prompt_tokens": 2002, "completion_tokens": 50, "calls": 1,
                     "list_price_usd": 0.01}  # fmt: skip
    logged = json.loads(llm.USAGE_LOG_PATH.read_text().splitlines()[0])
    assert logged["kind"] == "claude-cli" and logged["cache_read_tokens"] == 1900
    assert llm.tokens_used_today() == 0  # not in OpenAI's daily budget


@pytest.mark.parametrize(
    "bad",
    [
        reply(is_error=True),
        reply({"grade": 2, "reason": "x"}, code=1),
        reply(None),  # no structured output
        reply({"grade": 5, "reason": "x"}),  # outside the schema
        subprocess.CompletedProcess([], 1, "", "Not logged in"),
        subprocess.TimeoutExpired("claude", 180),
    ],
)
def test_a_failed_call_is_retried_then_raised_with_the_reason(bad):
    cli = FakeCli(bad, bad, bad)
    with pytest.raises(claude_cli.ClaudeCliError, match="試了 3 次"):
        ask(cli)
    assert len(cli.calls) == 3
    assert not llm.USAGE_LOG_PATH.exists()  # nothing answered, nothing logged


def test_a_retry_that_succeeds_returns_the_answer():
    cli = FakeCli(reply(is_error=True), reply({"grade": 1, "reason": "部分"}))
    assert ask(cli).grade == 1


def test_a_missing_claude_command_says_what_to_install():
    cli = FakeCli(FileNotFoundError("claude"))
    with pytest.raises(claude_cli.ClaudeCliError, match="安裝 Claude Code"):
        ask(cli)
