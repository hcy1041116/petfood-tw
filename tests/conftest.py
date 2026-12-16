import json
import os
from types import SimpleNamespace

import psycopg
import pytest

from petfood import llm
from petfood.db import migrate

TEST_DSN = os.environ.get(
    "PETFOOD_TEST_DSN", "postgresql://petfood:petfood@localhost:5434/petfood_test"
)
SCHEMAS = "raw, staging, core, meta, review, langgraph, search"


@pytest.fixture
def conn():
    """A migrated, empty test database. Fails loudly when the database is not running."""
    try:
        c = psycopg.connect(TEST_DSN, autocommit=True)  # same as petfood.db.connect
    except psycopg.OperationalError as exc:
        pytest.fail(f"test database not reachable; start it with `docker compose up -d db`: {exc}")
    c.execute(f"DROP SCHEMA IF EXISTS {SCHEMAS} CASCADE")
    migrate(c)
    yield c
    c.close()


def write_snapshot(root, date, rows):
    """A snapshot folder shaped like the ones `fetch_snapshot` writes."""
    folder = root / date
    folder.mkdir(parents=True)
    (folder / "page-00.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    manifest = {"snapshot_date": date, "pages": 1, "total_rows": len(rows)}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


# ── LLM: a fake model, and the `live` marker ─────────────────────────────

FAKE_KEY = "sk-test-not-a-real-key"


def pytest_collection_modifyitems(config, items):
    """Tests marked `live` call the real API and cost money: they run only with LIVE=1."""
    if os.getenv("LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="calls the real API; set LIVE=1 to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


class FakeClient:
    """A fake OpenAI client that returns the prepared outcomes in order (a string is a
    reply, an exception is raised). Running out means the code called the LLM more
    often than the test expected."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.outcomes:
            raise AssertionError(
                f"LLM called {len(self.calls)} times, the test prepared {len(self.calls) - 1}"
            )
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        message = SimpleNamespace(content=outcome)
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=len(outcome))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


@pytest.fixture
def fake_llm(monkeypatch, tmp_path):
    """No network, no money, no real key: fake settings, a FakeClient, and a usage log
    in a temporary folder. `fake_llm("reply 1", SomeError(...), "reply 2")`."""
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("OPENAI_MODEL", "fake-model")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MIN_INTERVAL_SECONDS", raising=False)
    monkeypatch.delenv("LLM_DAILY_TOKEN_BUDGET", raising=False)
    monkeypatch.setattr(llm, "BACKOFF_SECONDS", 0)
    monkeypatch.setattr(llm, "USAGE_LOG_PATH", tmp_path / "llm_usage.jsonl")

    def install(*outcomes):
        client = FakeClient(outcomes)
        monkeypatch.setattr(llm, "_get_client", lambda api_key: client)
        return client

    return install
