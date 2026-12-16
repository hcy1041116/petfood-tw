-- LLM suggestions for review issues, the human decisions on them, and the values
-- written back after approval. Nothing here changes raw or versioned source data.

-- One suggestion per (issue, product version): a product's next version gets a new one.
CREATE TABLE review.suggestion (
    suggestion_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    issue_id       bigint      NOT NULL REFERENCES review.issue,
    version_id     bigint      NOT NULL REFERENCES core.product_version,
    food_id        text        NOT NULL,
    thread_id      text        NOT NULL UNIQUE,  -- the LangGraph run that owns it
    ai_output      jsonb       NOT NULL,         -- the model's suggestion, as returned
    final_output   jsonb,                        -- what was approved (= ai_output, or the edit)
    status         text        NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'approved', 'edited', 'rejected')),
    blocked        boolean     NOT NULL,         -- failed the checks: cannot be approved as is
    block_reasons  jsonb       NOT NULL DEFAULT '[]',
    note           text,                         -- why it was rejected
    model          text        NOT NULL,
    prompt_tokens     integer,
    completion_tokens integer,
    created_at     timestamptz NOT NULL DEFAULT now(),
    reviewed_at    timestamptz,
    reviewer       text,
    written_at     timestamptz,                  -- when final_output reached core
    UNIQUE (issue_id, version_id),
    CHECK (status <> 'rejected' OR coalesce(btrim(note), '') <> ''),
    CHECK (status NOT IN ('approved', 'edited') OR final_output IS NOT NULL),
    CHECK (written_at IS NULL OR status IN ('approved', 'edited'))
);

-- Every human decision, append-only: the audit trail.
CREATE TABLE review.decision (
    decision_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    suggestion_id bigint      NOT NULL REFERENCES review.suggestion,
    action        text        NOT NULL CHECK (action IN ('approved', 'edited', 'rejected')),
    final_output  jsonb,
    note          text,
    reviewer      text        NOT NULL,
    decided_at    timestamptz NOT NULL DEFAULT now()
);

-- A human-approved reading of one product version's nutrition text.
-- kind: extract (values read from the text), no_value (the text has no numbers),
-- unreliable (the text contradicts itself: listed nutrients must not be used).
CREATE TABLE core.nutrition_curation (
    version_id    bigint      NOT NULL REFERENCES core.product_version,
    suggestion_id bigint      NOT NULL REFERENCES review.suggestion,
    food_id       text        NOT NULL,
    kind          text        NOT NULL CHECK (kind IN ('extract', 'no_value', 'unreliable')),
    curated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (version_id, suggestion_id)
);

-- Approved values; they take the place of the parser's value for that nutrient.
CREATE TABLE core.nutrient_curated (
    version_id    bigint  NOT NULL REFERENCES core.product_version,
    nutrient      text    NOT NULL,
    value         numeric,
    unit          text,
    bound         text,
    basis         text,
    serving_g     numeric,
    per_100g      numeric,          -- NULL when unreliable or not convertible
    raw           text    NOT NULL, -- the quoted source text
    unreliable    boolean NOT NULL DEFAULT false,
    suggestion_id bigint  NOT NULL REFERENCES review.suggestion,
    PRIMARY KEY (version_id, nutrient)
);

-- The value to use: an approved value first, else the parser's.
DROP VIEW core.product_nutrient;
CREATE VIEW core.product_nutrient AS
SELECT pv.food_id, c.nutrient, c.per_100g, c.bound, c.unit, c.basis, c.value, c.raw,
       'curated'::text AS source
  FROM core.product_version pv
  JOIN core.nutrient_curated c USING (version_id)
 WHERE pv.is_current
UNION ALL
SELECT pv.food_id, n.nutrient, n.per_100g, n.bound, n.unit, n.basis, n.value, n.raw,
       'parser'::text AS source
  FROM core.product_version pv
  JOIN core.nutrient_value n USING (version_id)
 WHERE pv.is_current AND n.rank = 1
   AND NOT EXISTS (SELECT 1 FROM core.nutrient_curated c
                    WHERE c.version_id = n.version_id AND c.nutrient = n.nutrient);
