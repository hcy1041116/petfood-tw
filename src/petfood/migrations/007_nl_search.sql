-- Natural-language search: what each question was understood as, and the answer given.
-- A question asked again reuses its conditions (and its answer, when the results are
-- the same), so it costs nothing and gives the same result.

CREATE SCHEMA search;

CREATE TABLE search.nl_query (
    question_key      text PRIMARY KEY,          -- sha256 of the parse prompt and the question
    question          text        NOT NULL,
    conditions        jsonb       NOT NULL,      -- nlsearch.Conditions
    answer            jsonb,                     -- nlsearch.Answer, NULL when none was asked for
    answer_for        jsonb,                     -- the food ids the answer was written from
    model             text        NOT NULL,      -- the model of the last real call
    prompt_tokens     integer     NOT NULL DEFAULT 0,  -- all calls for this question, summed
    completion_tokens integer     NOT NULL DEFAULT 0,
    asked             integer     NOT NULL DEFAULT 1,
    first_asked       timestamptz NOT NULL DEFAULT now(),
    last_asked        timestamptz NOT NULL DEFAULT now()
);
