-- Parsed nutrition per product version, and the review queue rules write to.

-- Which versions were parsed, by which parser version.
CREATE TABLE core.nutrition_parse (
    version_id     bigint PRIMARY KEY REFERENCES core.product_version,
    food_id        text        NOT NULL,
    parser_version text        NOT NULL,
    n_values       integer     NOT NULL,
    parsed_at      timestamptz NOT NULL DEFAULT now()
);

-- Every number found in the nutrition text.
CREATE TABLE core.nutrient_value (
    version_id bigint  NOT NULL REFERENCES core.nutrition_parse ON DELETE CASCADE,
    seq        integer NOT NULL,
    nutrient   text    NOT NULL,  -- protein, fat, phosphorus, energy, ...
    value      numeric NOT NULL,  -- as written
    unit       text,              -- as written, normalised: %, g, mg, kcal, ...
    bound      text,              -- min, max, approx, or NULL
    basis      text    NOT NULL,  -- per_100g, per_serving, per_pack, unspecified
    serving_g  numeric,
    per_100g   numeric,           -- % for mass nutrients, kcal for energy; NULL if unknown
    raw        text    NOT NULL,
    rank       integer NOT NULL,  -- 1 = the value to use for this nutrient
    PRIMARY KEY (version_id, seq)
);

-- The value to use, per current product and nutrient.
CREATE VIEW core.product_nutrient AS
SELECT pv.food_id, n.nutrient, n.per_100g, n.bound, n.unit, n.basis, n.value, n.raw
  FROM core.product_version pv
  JOIN core.nutrient_value n USING (version_id)
 WHERE pv.is_current AND n.rank = 1;

CREATE SCHEMA review;

-- One row per (product, rule, field). Rules re-run daily: a finding seen again
-- updates last_seen; one no longer seen is marked resolved, not deleted.
CREATE TABLE review.issue (
    issue_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    food_id     text        NOT NULL,
    rule_id     text        NOT NULL,
    field       text        NOT NULL,
    severity    text        NOT NULL CHECK (severity IN ('error', 'warn')),
    message     text        NOT NULL,
    evidence    jsonb       NOT NULL,
    status      text        NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    UNIQUE (food_id, rule_id, field)
);

CREATE TABLE review.rule_run (
    run_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at  timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    counts      jsonb       NOT NULL
);
