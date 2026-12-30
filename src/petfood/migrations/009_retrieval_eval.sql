-- Retrieval eval (slice 10): what each system returned for each question, and the
-- relevance judgments the scores are computed from. Rows are keyed by the question's
-- text, as in evals/nl_search_gold.jsonl. Rerunning a system replaces its rows.

CREATE TABLE search.eval_run (
    question   text             NOT NULL,
    system     text             NOT NULL,
    seconds    double precision NOT NULL,           -- retrieval time for this question
    tokens     jsonb            NOT NULL DEFAULT '{}',  -- LLM / embedding tokens spent
    detail     jsonb            NOT NULL DEFAULT '{}',  -- e.g. conditions used, matches
    run_at     timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (question, system)
);

CREATE TABLE search.eval_ranking (
    question text    NOT NULL,
    system   text    NOT NULL,
    rank     integer NOT NULL CHECK (rank >= 1),
    food_id  text    NOT NULL,
    score    double precision,
    PRIMARY KEY (question, system, rank),
    UNIQUE (question, system, food_id),
    FOREIGN KEY (question, system) REFERENCES search.eval_run ON DELETE CASCADE
);

-- One grade per judge: rule (a hard condition is broken -> 0), llm, human.
-- version_id: the product version that was shown, so a later change is visible.
CREATE TABLE search.relevance_label (
    question       text        NOT NULL,
    food_id        text        NOT NULL,
    judge          text        NOT NULL CHECK (judge IN ('rule', 'llm', 'human')),
    grade          smallint    NOT NULL CHECK (grade BETWEEN 0 AND 2),
    reason         text,
    model          text,        -- llm: the model; rule: which checks failed
    prompt_version text,
    version_id     bigint      REFERENCES core.product_version,
    labeled_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (question, food_id, judge)
);

-- The pairs labeled by hand, in a fixed order. The page never shows the
-- rule or LLM grade for them.
CREATE TABLE search.human_task (
    question text    NOT NULL,
    food_id  text    NOT NULL,
    ord      integer NOT NULL UNIQUE,
    stratum  text    NOT NULL,  -- why it was sampled: which system's top 10, or random
    PRIMARY KEY (question, food_id)
);
