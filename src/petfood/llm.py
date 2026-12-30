"""The single entry point for LLM calls: settings, timeout, retries, Chinese error
messages, pacing, a daily token budget, and a token usage log.

Any OpenAI-compatible service works:
set OPENAI_BASE_URL in .env for one that is not OpenAI.

    from petfood.llm import ask, ask_json
    ask("幫我摘要這段文字……", system="你是精簡的助理")
    ask_json("粗蛋白 30%以上", Reading).nutrient   # a reply off the schema is sent back once

Settings (.env, never committed; code refers to them by name only):
    OPENAI_API_KEY, OPENAI_MODEL           required
    OPENAI_BASE_URL                        optional, default OpenAI
    LLM_MIN_INTERVAL_SECONDS               optional, seconds between calls (rate limits)
    LLM_DAILY_TOKEN_BUDGET                 optional, tokens per UTC day before calls stop
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import openai
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"

# override=True: .env is the one source of settings and wins over stale shell variables.
# Tests set variables with monkeypatch after import, so they are not affected.
load_dotenv(ENV_PATH, override=True)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
TIMEOUT_SECONDS = 60.0
MAX_RETRIES = 2  # after the first failure, at most 2 more tries
BACKOFF_SECONDS = 1.0  # wait before a retry: 1 s, 2 s
# OpenAI's free daily tokens for shared traffic: 2.5M on the Build tier for small models,
# reset at 00:00 UTC. A request that crosses the quota is billed in full, so stop early.
DEFAULT_DAILY_TOKEN_BUDGET = 2_000_000

# One JSON line per successful call: time, model, tokens, seconds. Numbers only, never
# the prompt or the reply.
USAGE_LOG_PATH = PROJECT_ROOT / "data" / "logs" / "llm_usage.jsonl"

_last_call = 0.0  # time.monotonic() of the last request sent, for pacing


class LLMError(RuntimeError):
    """An error for callers: always in Chinese, never containing the key."""


class LLMConfigError(LLMError):
    """.env is not set up."""


class LLMFormatError(LLMError):
    """The reply still does not match the schema after asking the model to fix it."""


class LLMBudgetError(LLMError):
    """Today's token budget is used up; stop the batch instead of paying."""


def get_settings() -> tuple[str, str]:
    """(api_key, model); raises LLMConfigError when either is missing."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_MODEL", "").strip()
    missing = [n for n, v in (("OPENAI_API_KEY", api_key), ("OPENAI_MODEL", model)) if not v]
    if missing:
        hint = (
            "請在專案根目錄的 .env 填入這些值。"
            if ENV_PATH.exists()
            else "找不到 .env，請在專案根目錄建立 .env 並填入這些值。"
        )
        raise LLMConfigError(f"缺少設定：{'、'.join(missing)}。{hint}")
    return api_key, model


def model_name() -> str:
    return get_settings()[1]


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw.replace(",", "").replace("_", ""))
    except ValueError:
        raise LLMConfigError(f".env 的 {name} 不是數字：{raw!r}") from None


def _get_client(api_key: str) -> openai.OpenAI:
    # max_retries=0: ask() does its own retries, so they do not stack with the SDK's (3x3).
    return openai.OpenAI(
        api_key=api_key, base_url=_base_url(), timeout=TIMEOUT_SECONDS, max_retries=0
    )


def _base_url() -> str:
    # An empty OPENAI_BASE_URL means OpenAI: the SDK would treat "" as a URL.
    return os.getenv("OPENAI_BASE_URL", "").strip() or DEFAULT_BASE_URL


def ask(prompt: str, system: str | None = None, usage: dict | None = None) -> str:
    """One chat turn; returns the reply text, stripped.

    Pass a dict as `usage` to have this call's tokens added to it.
    """
    return _chat(_messages(prompt, system), usage)


def ask_json[T: BaseModel](
    prompt: str,
    schema: type[T],
    system: str | None = None,
    max_fix: int = 1,
    usage: dict | None = None,
) -> T:
    """Ask for JSON only, check it against `schema` (a pydantic model), return the object.

    A reply off the schema is sent back with the reason, up to `max_fix` times; then
    LLMFormatError. Code fences or extra text around the JSON are fine.
    """
    rule = "只回傳一個符合以下 JSON Schema 的 JSON，不要其他文字：\n" + json.dumps(
        schema.model_json_schema(), ensure_ascii=False
    )
    messages = _messages(prompt, f"{system}\n\n{rule}" if system else rule)

    for _ in range(1 + max_fix):
        reply = _chat(messages, usage)
        try:
            return _parse_json(reply, schema)
        except ValueError as e:  # pydantic's ValidationError is a ValueError too
            problem = _describe(e)
        messages = [
            *messages,
            {"role": "assistant", "content": reply},
            {
                "role": "user",
                "content": f"上一個回答不符合格式：{problem}\n請重新回答，只回傳 JSON。",
            },
        ]
    raise LLMFormatError(f"請模型重答 {max_fix} 次，格式仍然不對：{problem}")


def tokens_used_today(now: datetime | None = None) -> int:
    """Tokens logged since 00:00 UTC, when OpenAI's free daily quota resets."""
    if not USAGE_LOG_PATH.exists():
        return 0
    day = (now or datetime.now(UTC)).date().isoformat()
    total = 0
    for line in USAGE_LOG_PATH.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        # embeddings are not in the free daily quota: they are paid, and counted apart
        if r.get("utc_date") == day and r.get("kind", "chat") == "chat":
            total += (r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0)
    return total


def _check_budget() -> None:
    budget = _float_env("LLM_DAILY_TOKEN_BUDGET", DEFAULT_DAILY_TOKEN_BUDGET)
    used = tokens_used_today()
    if used >= budget:
        raise LLMBudgetError(
            f"今天（UTC）已用 {used:,} token，達到上限 {budget:,.0f}（LLM_DAILY_TOKEN_BUDGET）。"
            "為了不超過免費額度先停下來；明天 08:00（台灣時間）後再跑，或調高上限。"
        )


def _pace() -> None:
    global _last_call
    interval = _float_env("LLM_MIN_INTERVAL_SECONDS", 0.0)
    wait = _last_call + interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()


def _messages(prompt: str, system: str | None) -> list[dict[str, str]]:
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return messages


def _chat(messages: list[dict[str, str]], usage: dict | None = None) -> str:
    """Send the conversation; handle timeout, retries, errors; log tokens on success."""
    api_key, model = get_settings()
    _check_budget()
    client = _get_client(api_key)
    start = time.perf_counter()

    last_error: openai.APIError | None = None
    for attempt in range(1 + MAX_RETRIES):
        if attempt:
            time.sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
        _pace()
        try:
            resp = client.chat.completions.create(model=model, messages=messages)
        except openai.APIError as e:
            if not _is_retryable(e):
                # from None: keep the original exception (which may hold key fragments)
                # out of the traceback
                raise LLMError(_explain(e, model)) from None
            last_error = e
            continue
        record = _log_usage(model, resp, time.perf_counter() - start, attempt + 1)
        if usage is not None:
            for k in ("prompt_tokens", "completion_tokens"):
                usage[k] = usage.get(k, 0) + (record[k] or 0)
            usage["calls"] = usage.get("calls", 0) + 1
        return (resp.choices[0].message.content or "").strip()

    raise LLMError(f"已重試 {MAX_RETRIES} 次仍失敗：{_explain(last_error, model)}") from None


# Embeddings (natural-language search). Not in OpenAI's free daily tokens,
# so every run that embeds products says what it will cost before it starts.
DEFAULT_EMBED_MODEL = "text-embedding-3-small"
EMBED_DIMENSIONS = 1536
EMBED_USD_PER_MILLION = {"text-embedding-3-small": 0.02, "text-embedding-3-large": 0.13}


def embed_model() -> str:
    return os.getenv("OPENAI_EMBED_MODEL", "").strip() or DEFAULT_EMBED_MODEL


def embed(texts: list[str], usage: dict | None = None) -> list[list[float]]:
    """Vectors for texts, in order. Same retries and errors as chat; logged as kind=embedding."""
    api_key, _ = get_settings()
    model = embed_model()
    client = _get_client(api_key)
    start = time.perf_counter()
    last_error: openai.APIError | None = None
    for attempt in range(1 + MAX_RETRIES):
        if attempt:
            time.sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
        _pace()
        try:
            resp = client.embeddings.create(model=model, input=texts)
        except openai.APIError as e:
            if not _is_retryable(e):
                raise LLMError(_explain(e, model)) from None
            last_error = e
            continue
        record = _log_usage(model, resp, time.perf_counter() - start, attempt + 1, "embedding")
        if usage is not None:
            usage["embed_tokens"] = usage.get("embed_tokens", 0) + (record["prompt_tokens"] or 0)
            usage["embed_calls"] = usage.get("embed_calls", 0) + 1
        vectors = [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
        if len(vectors) != len(texts):
            raise LLMError(f"送出 {len(texts)} 段文字，只拿回 {len(vectors)} 個向量")
        return vectors
    raise LLMError(f"已重試 {MAX_RETRIES} 次仍失敗：{_explain(last_error, model)}") from None


def _log_usage(model: str, resp, seconds: float, attempts: int, kind: str = "chat") -> dict:
    """Some compatible services return no usage; that is logged as null."""
    u = getattr(resp, "usage", None)
    now = datetime.now(UTC)
    record = {
        "time": now.astimezone().isoformat(timespec="seconds"),
        "utc_date": now.date().isoformat(),
        "kind": kind,
        "model": model,
        "prompt_tokens": getattr(u, "prompt_tokens", None),
        "completion_tokens": getattr(u, "completion_tokens", None),
        "seconds": round(seconds, 2),
        "attempts": attempts,
    }
    USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with USAGE_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def _parse_json[T: BaseModel](text: str, schema: type[T]) -> T:
    """Find every JSON value in the reply and try them from the last one back.

    From the back, because a model sometimes gives a first version, then a "fixed" one.
    """
    decoder = json.JSONDecoder()
    candidates = []
    i = 0
    while (i := _next_bracket(text, i)) >= 0:
        try:
            value, i = decoder.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        candidates.append(value)
    if not candidates:
        raise ValueError("回答裡找不到 JSON")

    error: ValidationError | None = None
    for value in reversed(candidates):
        try:
            return schema.model_validate(value)
        except ValidationError as e:
            error = error or e  # report the last candidate's error: closest to the intent
    raise error


def _next_bracket(text: str, start: int) -> int:
    hits = [j for j in (text.find("{", start), text.find("[", start)) if j >= 0]
    return min(hits) if hits else -1


def _describe(e: ValueError) -> str:
    """One line for the model's retry and for LLMFormatError."""
    if isinstance(e, ValidationError):
        return "；".join(
            f"{'.'.join(map(str, err['loc'])) or '整體'}：{err['msg']}" for err in e.errors()
        )
    return str(e)


# 429s that are about money, not speed: waiting does not help
MONEY_CODES = ("insufficient_quota", "api_key_spend_limit_exceeded")


def _is_retryable(e: openai.APIError) -> bool:
    """Retry only transient errors: network, timeout, rate limit, 5xx. Not an empty quota."""
    if isinstance(e, openai.RateLimitError):
        return getattr(e, "code", None) not in MONEY_CODES
    return isinstance(e, (openai.APIConnectionError, openai.InternalServerError))


def _explain(e: openai.APIError | None, model: str) -> str:
    if isinstance(e, openai.APITimeoutError):
        return f"逾時（超過 {TIMEOUT_SECONDS:.0f} 秒沒回應），可能是網路慢或 prompt 太長。"
    if isinstance(e, openai.APIConnectionError):
        host = urlsplit(_base_url()).netloc or _base_url()
        return f"連不上 API 伺服器（{host}），請檢查網路、VPN/Proxy，以及 .env 的 OPENAI_BASE_URL。"
    if isinstance(e, openai.AuthenticationError):
        return "金鑰無效（401），請確認 .env 的 OPENAI_API_KEY 有貼完整、沒有失效。"
    if isinstance(e, openai.PermissionDeniedError):
        return "沒有權限（403），這把金鑰不能使用這個模型，或所在地區不支援。"
    if isinstance(e, openai.NotFoundError):
        return (
            f"找不到模型「{model}」（404），請確認 OPENAI_MODEL 拼字、這把金鑰有權限使用它，"
            "以及有設 OPENAI_BASE_URL 時，網址的路徑是否正確。"
        )
    if isinstance(e, openai.RateLimitError):
        code = getattr(e, "code", None)
        if code == "insufficient_quota":
            return "額度用完（429 insufficient_quota），請到帳戶加值或換一把金鑰。"
        if code == "api_key_spend_limit_exceeded":
            return (
                "這把金鑰到了它自己設定的花費上限（429 api_key_spend_limit_exceeded），"
                "要到 OpenAI 後台的 API keys 調高上限，或換一把金鑰。"
            )
        return (
            f"請求太頻繁（429 {code}），稍等再試，或調大 LLM_MIN_INTERVAL_SECONDS。"
            f"服務的原文：{e.message[:300]}"
        )
    if isinstance(e, openai.InternalServerError):
        return f"API 伺服器錯誤（{e.status_code}），通常是暫時性的。"
    if isinstance(e, openai.BadRequestError):
        return f"請求內容有誤（400）：{e.message}"
    if isinstance(e, openai.APIStatusError):
        return f"API 回傳錯誤（{e.status_code}）：{e.message}"
    return f"未預期的錯誤：{type(e).__name__}"
