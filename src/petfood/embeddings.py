"""Product embeddings for the fuzzy part of a question ("挑嘴", "軟一點").

Model: OpenAI text-embedding-3-small (docs/research/2026-12-17-nl-search.md).
Local models were tried first on 1,000 real products (2026-12-17): the multilingual
MiniLM ran at 40 texts/s with poor matches, and jina-v2-base-zh did not finish 1,000
in 10 minutes. Embeddings are not in OpenAI's free daily tokens, so a run says what it
will cost first and only embeds what is missing or changed.

Until vectors exist, search runs on the exact conditions alone and the page says the
fuzzy part was not used.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable

import psycopg

from petfood import llm

Embedder = Callable[[str], list[float]]
BATCH = 100
INGREDIENT_CHARS = 300


def text_for(name, item_type, suitable_for, ingredients) -> str:
    """What a product is embedded as: name, type, who it is for, the start of the
    ingredients. Nutrition numbers are left to the exact conditions."""
    parts = [
        name or "",
        item_type or "",
        suitable_for or "",
        (ingredients or "")[:INGREDIENT_CHARS],
    ]
    return re.sub(r"\s+", " ", "｜".join(parts)).strip()


def _hash(text: str, model: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()


def pending(conn: psycopg.Connection, limit: int | None = None) -> list[tuple[str, int, str]]:
    """(food_id, version_id, text) for current products with no vector for this text
    and model. Ordered by a hash of the id: a fixed sample spread over the whole set."""
    model = llm.embed_model()
    rows = conn.execute(
        """
        SELECT p.food_id, pv.version_id, p.name, p.item_type, p.suitable_for, p.ingredients,
               e.text_hash
          FROM core.product_public p
          JOIN core.product_version pv ON pv.food_id = p.food_id AND pv.is_current
          LEFT JOIN search.product_embedding e ON e.food_id = p.food_id
         ORDER BY md5(p.food_id)
        """
    ).fetchall()
    out = []
    for food_id, version_id, name, item_type, suitable_for, ingredients, old_hash in rows:
        text = text_for(name, item_type, suitable_for, ingredients)
        if old_hash != _hash(text, model):
            out.append((food_id, version_id, text))
            if limit is not None and len(out) >= limit:
                break
    return out


def estimate_usd(tokens: int, model: str | None = None) -> float | None:
    price = llm.EMBED_USD_PER_MILLION.get(model or llm.embed_model())
    return None if price is None else tokens / 1e6 * price


def build(
    conn: psycopg.Connection,
    items: list[tuple[str, int, str]],
    embed: Callable[[list[str], dict], list[list[float]]] | None = None,
    usage: dict | None = None,
    on_batch: Callable[[int, int], None] | None = None,
) -> int:
    """Embed items in batches and upsert them. Each batch commits on its own, so an
    interrupted run keeps what it finished and the next run picks up the rest."""
    embed = embed or (lambda texts, u: llm.embed(texts, u))
    usage = usage if usage is not None else {}
    model = llm.embed_model()
    done = 0
    for i in range(0, len(items), BATCH):
        batch = items[i : i + BATCH]
        vectors = embed([t for _, _, t in batch], usage)
        with conn.transaction():
            for (food_id, version_id, text), vec in zip(batch, vectors, strict=True):
                conn.execute(
                    """
                    INSERT INTO search.product_embedding
                           (food_id, version_id, model, text_hash, embedding)
                    VALUES (%s, %s, %s, %s, %s::halfvec)
                    ON CONFLICT (food_id) DO UPDATE
                       SET version_id = excluded.version_id, model = excluded.model,
                           text_hash = excluded.text_hash, embedding = excluded.embedding,
                           embedded_at = now()
                    """,
                    (food_id, version_id, model, _hash(text, model), str(vec)),
                )
        done += len(batch)
        if on_batch:
            on_batch(done, len(items))
    return done


def coverage(conn: psycopg.Connection) -> tuple[int, int]:
    """(products with a vector from the current model, current products)."""
    if not table_ready(conn):
        return 0, conn.execute("SELECT count(*) FROM core.product_public").fetchone()[0]
    return conn.execute(
        """
        SELECT count(e.food_id), count(*)
          FROM core.product_public p
          LEFT JOIN search.product_embedding e ON e.food_id = p.food_id AND e.model = %s
        """,
        (llm.embed_model(),),
    ).fetchone()


def table_ready(conn: psycopg.Connection) -> bool:
    found = conn.execute("SELECT to_regclass('search.product_embedding')").fetchone()[0]
    if found is None:
        return False
    return conn.execute("SELECT EXISTS (SELECT 1 FROM search.product_embedding)").fetchone()[0]


_question_vectors: dict[str, list[float]] = {}


def embedder_or_none(conn: psycopg.Connection) -> Embedder | None:
    """An embedder for questions, or None when no product has a vector yet.
    The same question's vector is reused while the process runs."""
    if not table_ready(conn):
        return None

    def embed(text: str, usage: dict | None = None) -> list[float]:
        if text not in _question_vectors:
            _question_vectors[text] = llm.embed([text], usage)[0]
        return _question_vectors[text]

    return embed
