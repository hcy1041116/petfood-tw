-- One vector per current product, for the fuzzy part of a question.
-- halfvec: half the size of vector, and indexable past 2,000 dimensions if ever needed.
-- No HNSW index yet: search filters first and then ranks the rest exactly (perfect
-- recall); ~100k rows do not need an approximate index (nl-search survey, conclusion 4).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE search.product_embedding (
    food_id     text PRIMARY KEY,
    version_id  bigint      NOT NULL REFERENCES core.product_version,
    model       text        NOT NULL,
    text_hash   text        NOT NULL,  -- sha256 of the text embedded: re-embed only on change
    embedding   halfvec(1536) NOT NULL,
    embedded_at timestamptz NOT NULL DEFAULT now()
);
