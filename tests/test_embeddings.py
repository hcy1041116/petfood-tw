"""Product embeddings with fake vectors: what gets embedded, that a re-run embeds
nothing new, and that similarity only orders what the exact conditions let through."""

import json
from types import SimpleNamespace

import pytest

from petfood import embeddings, llm, nlsearch
from petfood.nlsearch import Conditions
from tests.test_load_open import product
from tests.test_rules import setup

DIM = 1536
PRODUCTS = [
    product("F1", fname="軟嫩雞肉條", fmat="雞肉", fusage1="犬"),
    product("F2", fname="硬骨頭", fmat="牛皮", fusage1="犬"),
    product("F3", fname="鮭魚貓餅乾", fmat="鮭魚", fusage1="貓"),
    product("F4", fname="軟嫩鴨肉片", fmat="鴨肉", fusage1="犬"),
]


def vec(*hot):
    v = [0.0] * DIM
    for i in hot:
        v[i] = 1.0
    return v


def fake_embed(texts, usage):
    usage["embed_calls"] = usage.get("embed_calls", 0) + 1
    # "軟嫩" products point one way, everything else another
    return [vec(0) if "軟嫩" in t else vec(1) for t in texts]


@pytest.fixture
def db(conn, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    return conn


def test_text_is_name_type_use_and_ingredients():
    t = embeddings.text_for("雞肉條", "零食", "犬", "雞肉\n 甘油" + "x" * 400)

    assert t.startswith("雞肉條｜零食｜犬｜雞肉 甘油")
    assert len(t) == len("雞肉條｜零食｜犬｜") + embeddings.INGREDIENT_CHARS - 1  # one \n squashed


def test_build_embeds_each_product_once(db):
    usage = {}

    assert len(embeddings.pending(db)) == 4
    assert embeddings.build(db, embeddings.pending(db), embed=fake_embed, usage=usage) == 4
    assert embeddings.pending(db) == []
    assert embeddings.coverage(db) == (4, 4)
    assert usage["embed_calls"] == 1  # one batch


def test_a_changed_product_is_embedded_again(db, tmp_path):
    embeddings.build(db, embeddings.pending(db), embed=fake_embed)
    changed = [p if p["ID"] != "F2" else {**p, "fmat": "牛皮、雞肉"} for p in PRODUCTS]
    setup(db, tmp_path, changed, date="2026-12-15")

    assert [food_id for food_id, _, _ in embeddings.pending(db)] == ["F2"]


def test_limit_takes_a_fixed_sample(db):
    first = embeddings.pending(db, limit=2)

    assert len(first) == 2 and embeddings.pending(db, limit=2) == first


def test_no_vectors_means_no_embedder(db):
    assert embeddings.embedder_or_none(db) is None
    embeddings.build(db, embeddings.pending(db), embed=fake_embed)
    assert embeddings.embedder_or_none(db) is not None


def test_similarity_orders_only_what_the_conditions_allow(db):
    embeddings.build(db, embeddings.pending(db), embed=fake_embed)
    c = Conditions(species="dog", semantic="軟一點")

    got = nlsearch.retrieve(db, c, vector=vec(0))

    ids = [r["food_id"] for r in got["rows"]]
    assert set(ids[:2]) == {"F1", "F4"}  # the "soft" ones first
    assert ids[2] == "F2" and "F3" not in ids  # the cat product never, however similar
    assert got["rows"][0]["similarity"] == pytest.approx(1.0, abs=1e-3)


def test_products_without_a_vector_still_match(db):
    embeddings.build(db, [i for i in embeddings.pending(db) if i[0] == "F2"], embed=fake_embed)
    c = Conditions(species="dog", semantic="軟一點")

    ids = [r["food_id"] for r in nlsearch.retrieve(db, c, vector=vec(1))["rows"]]

    assert ids[0] == "F2" and set(ids[1:]) == {"F1", "F4"}


def test_no_semantic_wish_means_no_similarity(db):
    embeddings.build(db, embeddings.pending(db), embed=fake_embed)

    got = nlsearch.retrieve(db, Conditions(species="dog"), vector=vec(0))

    assert all(r["similarity"] is None for r in got["rows"])


# ── llm.embed ────────────────────────────────────────────────────────────


def fake_client(dim=3):
    calls = []

    def create(model, input):
        calls.append((model, input))
        data = [SimpleNamespace(index=i, embedding=[float(i)] * dim) for i in range(len(input))]
        return SimpleNamespace(data=list(reversed(data)),
                               usage=SimpleNamespace(prompt_tokens=7 * len(input)))  # fmt: skip

    return SimpleNamespace(embeddings=SimpleNamespace(create=create)), calls


def test_embed_keeps_order_and_logs_tokens_apart_from_chat(fake_llm, monkeypatch):
    fake_llm()
    client, calls = fake_client()
    monkeypatch.setattr(llm, "_get_client", lambda api_key: client)
    usage = {}

    got = llm.embed(["a", "b"], usage)

    assert got == [[0.0] * 3, [1.0] * 3]  # sorted by index, not by arrival
    assert calls == [("text-embedding-3-small", ["a", "b"])]
    assert usage == {"embed_tokens": 14, "embed_calls": 1}
    logged = [json.loads(line) for line in llm.USAGE_LOG_PATH.read_text().splitlines()]
    assert logged[-1]["kind"] == "embedding"
    assert llm.tokens_used_today() == 0  # not in the free chat quota


def test_embed_cost_estimate():
    assert embeddings.estimate_usd(14_748_463, "text-embedding-3-small") == pytest.approx(
        0.295, abs=1e-3
    )
    assert embeddings.estimate_usd(1000, "some-other-model") is None
