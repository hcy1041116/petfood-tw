import json
from datetime import UTC, datetime
from typing import Literal

import httpx2 as httpx  # openai 3.x uses httpx2
import openai
import pytest
from pydantic import BaseModel

from petfood import llm

_REQ = httpx.Request("POST", "https://api.example.test/v1/chat/completions")


def _timeout():
    return openai.APITimeoutError(request=_REQ)


def test_ask_returns_reply_and_sends_system_prompt(fake_llm):
    client = fake_llm("  你好！  ")

    assert llm.ask("打個招呼", system="你很有禮貌") == "你好！"
    call = client.calls[0]
    assert call["model"] == "fake-model"
    assert call["messages"] == [
        {"role": "system", "content": "你很有禮貌"},
        {"role": "user", "content": "打個招呼"},
    ]


def test_missing_settings_raises_chinese_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)

    with pytest.raises(llm.LLMConfigError, match="缺少設定：OPENAI_API_KEY、OPENAI_MODEL"):
        llm.ask("hi")


def test_retries_transient_errors_then_succeeds(fake_llm):
    client = fake_llm(_timeout(), _timeout(), "第三次成功")

    assert llm.ask("hi") == "第三次成功"
    assert len(client.calls) == 3


def test_gives_up_after_two_retries_without_chaining_the_error(fake_llm):
    client = fake_llm(_timeout(), _timeout(), _timeout())

    with pytest.raises(llm.LLMError, match="已重試 2 次仍失敗") as excinfo:
        llm.ask("hi")
    assert len(client.calls) == 3
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True


def test_auth_error_is_not_retried_and_hides_key(fake_llm):
    fake_key, _ = llm.get_settings()
    err = openai.AuthenticationError(
        f"Incorrect API key provided: {fake_key}",
        response=httpx.Response(401, request=_REQ),
        body=None,
    )
    client = fake_llm(err)

    with pytest.raises(llm.LLMError, match="401") as excinfo:
        llm.ask("hi")
    assert len(client.calls) == 1
    assert fake_key not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


def test_empty_quota_is_not_retried(fake_llm):
    err = openai.RateLimitError(
        "quota", response=httpx.Response(429, request=_REQ), body={"code": "insufficient_quota"}
    )
    err.code = "insufficient_quota"
    client = fake_llm(err)

    with pytest.raises(llm.LLMError, match="insufficient_quota"):
        llm.ask("hi")
    assert len(client.calls) == 1


def _rate_limit(code, message="Rate limit reached"):
    err = openai.RateLimitError(
        message, response=httpx.Response(429, request=_REQ), body={"code": code}
    )
    err.code = code
    return err


def test_a_key_spend_limit_is_not_retried_and_says_so(fake_llm):
    # what OpenAI sent on 2026-12-26 when the key's own spend limit was reached
    client = fake_llm(_rate_limit("api_key_spend_limit_exceeded", "Your API key has reached"))

    with pytest.raises(llm.LLMError, match="花費上限"):
        llm.ask("hi")
    assert len(client.calls) == 1


def test_an_unknown_429_shows_what_the_service_said(fake_llm):
    err = _rate_limit("something_new", "Limit on tokens per day (TPD) reached")
    fake_llm(err, err, err)

    with pytest.raises(llm.LLMError, match="tokens per day"):
        llm.ask("hi")


def test_each_successful_call_logs_tokens_but_not_the_prompt(fake_llm):
    fake_llm(_timeout(), "好")

    llm.ask("機密的輸入內容")

    lines = llm.USAGE_LOG_PATH.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    assert len(lines) == 1
    assert (record["model"], record["prompt_tokens"], record["attempts"]) == ("fake-model", 10, 2)
    assert record["utc_date"] == datetime.now(UTC).date().isoformat()
    assert "機密" not in lines[0]


def test_usage_dict_adds_up_tokens_across_calls(fake_llm):
    fake_llm("abc", "de")
    usage = {}

    llm.ask("1", usage=usage)
    llm.ask("2", usage=usage)

    assert usage == {"prompt_tokens": 20, "completion_tokens": 5, "calls": 2}


# ── pacing and the daily budget ─────────────────────────────


def test_calls_are_spaced_by_the_minimum_interval(fake_llm, monkeypatch):
    fake_llm("a", "b")
    monkeypatch.setenv("LLM_MIN_INTERVAL_SECONDS", "13")
    clock = {"now": 1000.0}
    slept = []
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock["now"])

    def sleep(s):
        slept.append(s)
        clock["now"] += s

    monkeypatch.setattr(llm.time, "sleep", sleep)
    monkeypatch.setattr(llm, "_last_call", 0.0)

    llm.ask("1")
    clock["now"] += 3
    llm.ask("2")

    assert slept == [10.0]


def test_stops_before_calling_when_todays_budget_is_used(fake_llm, monkeypatch):
    client = fake_llm("a", "b")
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "15")

    llm.ask("1")  # 10 + 1 tokens: still under 15
    llm.ask("2")  # 22 now
    with pytest.raises(llm.LLMBudgetError, match="已用 22 token"):
        llm.ask("3")
    assert len(client.calls) == 2


def test_budget_counts_only_today_in_utc(fake_llm):
    fake_llm()
    llm.USAGE_LOG_PATH.write_text(
        json.dumps({"utc_date": "2026-12-15", "prompt_tokens": 900, "completion_tokens": 100})
        + "\n"
        + json.dumps({"utc_date": "2026-12-16", "prompt_tokens": 30, "completion_tokens": None})
        + "\n",
        encoding="utf-8",
    )

    assert llm.tokens_used_today(datetime(2026, 12, 16, 3, tzinfo=UTC)) == 30


def test_a_budget_that_is_not_a_number_is_a_config_error(fake_llm, monkeypatch):
    fake_llm("a")
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "lots")

    with pytest.raises(llm.LLMConfigError, match="LLM_DAILY_TOKEN_BUDGET"):
        llm.ask("hi")


# ── ask_json ─────────────────────────────


class Sentiment(BaseModel):
    label: Literal["正面", "負面", "中立"]
    reason: str


def test_ask_json_returns_validated_object_and_states_the_format(fake_llm):
    client = fake_llm('{"label": "正面", "reason": "誇好吃"}')

    result = llm.ask_json("這家店很好吃", Sentiment, system="你是評論分析助理")

    assert result == Sentiment(label="正面", reason="誇好吃")
    system = client.calls[0]["messages"][0]["content"]
    assert system.startswith("你是評論分析助理") and "JSON Schema" in system


def test_ask_json_handles_code_fences_and_extra_text(fake_llm):
    fake_llm('好的，結果如下：\n```json\n{"label": "負面", "reason": "等太久"}\n```\n希望有幫助')

    assert llm.ask_json("等了一小時", Sentiment).label == "負面"


def test_ask_json_prefers_the_last_valid_json_when_model_corrects_itself(fake_llm):
    fake_llm('{"label": "正面", "reason": "x"} 更正：{"label": "中立", "reason": "y"}')

    assert llm.ask_json("還可以", Sentiment).label == "中立"


def test_ask_json_sends_the_error_back_and_accepts_the_fixed_answer(fake_llm):
    client = fake_llm('{"label": "很棒", "reason": "x"}', '{"label": "正面", "reason": "x"}')

    assert llm.ask_json("讚", Sentiment).label == "正面"
    retry = client.calls[1]["messages"]
    assert retry[-2] == {"role": "assistant", "content": '{"label": "很棒", "reason": "x"}'}
    assert retry[-1]["content"].startswith("上一個回答不符合格式：label")


def test_ask_json_gives_up_after_max_fix(fake_llm):
    client = fake_llm("我覺得是正面", "還是正面喔")

    with pytest.raises(llm.LLMFormatError, match="重答 1 次，格式仍然不對：回答裡找不到 JSON"):
        llm.ask_json("讚", Sentiment)
    assert len(client.calls) == 2


# ── base URL ─────────────────────────────


def test_base_url_from_env_points_the_client_at_another_provider(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:11434/v1")
    assert str(llm._get_client("k").base_url) == "http://localhost:11434/v1/"

    monkeypatch.setenv("OPENAI_BASE_URL", "")  # empty means OpenAI, not the URL ""
    assert str(llm._get_client("k").base_url) == "https://api.openai.com/v1/"


def test_connection_error_names_the_base_url_host(fake_llm, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:11434/v1")
    err = openai.APIConnectionError(request=_REQ)
    fake_llm(err, err, err)

    with pytest.raises(llm.LLMError) as excinfo:
        llm.ask("hi")
    assert "localhost:11434" in str(excinfo.value)
    assert "OPENAI_BASE_URL" in str(excinfo.value)


@pytest.mark.live
def test_live_api_call():
    reply = llm.ask("只回答阿拉伯數字，不要其他文字：1+1=?")
    assert "2" in reply
