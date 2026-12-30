"""Ask Claude through the `claude` command line (Claude Code's print mode).

It runs through Claude Code, so no separate API key is needed for a second judge from
another vendor. Each call is one fresh session with no tools, no MCP
servers, no settings files and no project instructions: only the system prompt given
here and the prompt. The reply is checked against the JSON schema by the CLI itself
(`--json-schema`), and again here by pydantic.

Every call is logged to data/logs/llm_usage.jsonl as kind "claude-cli", which the
OpenAI daily budget does not count.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, ValidationError

from petfood import llm

MODEL = "claude-sonnet-5-6"
TIMEOUT_SECONDS = 180
ATTEMPTS = 3
RETRY_WAIT_SECONDS = 15

# an empty folder to run in, so no project instruction file is picked up
_cwd: str | None = None


class ClaudeCliError(RuntimeError):
    pass


def command(system: str, schema: dict, model: str) -> list[str]:
    return [
        "claude", "-p",
        "--model", model,
        "--system-prompt", system,
        "--tools", "",
        "--strict-mcp-config",
        "--setting-sources", "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--output-format", "json",
        "--json-schema", json.dumps(schema, ensure_ascii=False),
    ]  # fmt: skip


Runner = Callable[[list[str], str], subprocess.CompletedProcess]


def _run(cmd: list[str], prompt: str) -> subprocess.CompletedProcess:
    global _cwd
    _cwd = _cwd or tempfile.mkdtemp(prefix="petfood-claude-")
    return subprocess.run(
        cmd,
        input=prompt,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        cwd=_cwd,
        check=False,  # the exit code is read in _parse, with the reply
    )


def ask_json[T: BaseModel](
    prompt: str,
    schema: type[T],
    system: str,
    model: str = MODEL,
    usage: dict | None = None,
    run: Runner = _run,
    wait: Callable[[float], None] = time.sleep,
) -> T:
    """One structured answer. Retries a failed call twice, then raises with the reason."""
    cmd = command(system, schema.model_json_schema(), model)
    error = ""
    for attempt in range(1, ATTEMPTS + 1):
        start = time.perf_counter()
        try:
            done = run(cmd, prompt)
        except subprocess.TimeoutExpired:
            error = f"沒有在 {TIMEOUT_SECONDS} 秒內回覆"
        except FileNotFoundError as e:
            raise ClaudeCliError("找不到 claude 指令：要先安裝 Claude Code 並登入") from e
        else:
            try:
                reply = _parse(done)
                answer = schema.model_validate(reply["structured_output"])
            except (ClaudeCliError, ValidationError) as e:
                error = str(e)
            else:
                record = _log(model, reply, time.perf_counter() - start, attempt)
                if usage is not None:
                    for k in ("prompt_tokens", "completion_tokens"):
                        usage[k] = usage.get(k, 0) + record[k]
                    usage["calls"] = usage.get("calls", 0) + 1
                    usage["list_price_usd"] = usage.get("list_price_usd", 0) + (
                        record["list_price_usd"] or 0
                    )
                return answer
        if attempt < ATTEMPTS:
            wait(RETRY_WAIT_SECONDS * attempt)
    raise ClaudeCliError(f"claude -p 試了 {ATTEMPTS} 次都失敗：{error}")


def _parse(done: subprocess.CompletedProcess) -> dict:
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        tail = (done.stderr or done.stdout or "").strip()[-300:]
        raise ClaudeCliError(f"exit {done.returncode}，輸出不是 JSON：{tail}") from None
    if not isinstance(reply, dict):
        raise ClaudeCliError(f"輸出不是 JSON 物件：{str(reply)[:300]}")
    if done.returncode != 0 or reply.get("is_error"):
        raise ClaudeCliError(
            f"exit {done.returncode}，{reply.get('subtype')}：{str(reply.get('result'))[:300]}"
        )
    if not isinstance(reply.get("structured_output"), dict):
        raise ClaudeCliError(f"回覆沒有照 JSON schema：{str(reply.get('result'))[:300]}")
    return reply


def _log(model: str, reply: dict, seconds: float, attempts: int) -> dict:
    u = reply.get("usage") or {}
    now = datetime.now(UTC)
    record = {
        "time": now.astimezone().isoformat(timespec="seconds"),
        "utc_date": now.date().isoformat(),
        "kind": "claude-cli",
        "model": model,
        # everything the model read, cached or not
        "prompt_tokens": (u.get("input_tokens") or 0)
        + (u.get("cache_creation_input_tokens") or 0)
        + (u.get("cache_read_input_tokens") or 0),
        "completion_tokens": u.get("output_tokens") or 0,
        "cache_read_tokens": u.get("cache_read_input_tokens") or 0,
        # what the call would cost on the API; the subscription is not billed per call
        "list_price_usd": reply.get("total_cost_usd"),
        "seconds": round(seconds, 2),
        "attempts": attempts,
    }
    llm.USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with llm.USAGE_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record
