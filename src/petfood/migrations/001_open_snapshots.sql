-- Source ① (open data): snapshot log, staging, and product history (SCD Type 2).

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS core;

-- One row per snapshot loaded, with what changed compared with the previous one.
CREATE TABLE raw.open_snapshot (
    snapshot_date date PRIMARY KEY,
    manifest      jsonb       NOT NULL,
    row_count     integer     NOT NULL,
    added         integer     NOT NULL,
    changed       integer     NOT NULL,
    removed       integer     NOT NULL,
    unchanged     integer     NOT NULL,
    loaded_at     timestamptz NOT NULL DEFAULT now()
);

-- The snapshot being loaded right now; emptied at the start of every load.
CREATE TABLE staging.open_product (
    food_id     text  PRIMARY KEY,
    record      jsonb NOT NULL,
    record_hash text  NOT NULL
);

-- Every version of every product. A new row only when the record changes.
-- valid_from: first snapshot that showed this version.
-- valid_to:   first snapshot that no longer showed it (NULL while current).
CREATE TABLE core.product_version (
    version_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    food_id     text    NOT NULL,
    record      jsonb   NOT NULL,
    record_hash text    NOT NULL,
    valid_from  date    NOT NULL,
    valid_to    date,
    is_current  boolean NOT NULL DEFAULT true,
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    CHECK (is_current = (valid_to IS NULL))
);
CREATE UNIQUE INDEX product_version_one_current ON core.product_version (food_id) WHERE is_current;
CREATE INDEX product_version_food_id ON core.product_version (food_id, valid_from);

-- Current products with readable column names.
CREATE VIEW core.product AS
SELECT
    food_id,
    record ->> 'fname'      AS name,
    record ->> 'fitem'      AS item_type,
    record ->> 'fsource'    AS source_type,
    record ->> 'fwcn'       AS package,
    record ->> 'fmat'       AS ingredients,
    record ->> 'fnut'       AS nutrition_text,
    record ->> 'fusage1'    AS suitable_for,
    record ->> 'fusage2'    AS usage,
    record ->> 'fusage3'    AS storage,
    record ->> 'forigin'    AS origin,
    CASE
        WHEN record ->> 'flegalname' LIKE '【個人】%' THEN 'individual'
        WHEN record ->> 'flegalname' LIKE '【公司】%' THEN 'company'
        ELSE 'other'
    END AS filer_type,
    regexp_replace(record ->> 'flegalname', '^【[^】]*】', '') AS filer_name,
    valid_from AS version_since
FROM core.product_version
WHERE is_current;

-- The same, safe to publish: individual filers' names are masked.
CREATE VIEW core.product_public AS
SELECT
    food_id, name, item_type, source_type, package, ingredients, nutrition_text,
    suitable_for, usage, storage, origin, filer_type,
    CASE WHEN filer_type = 'individual' THEN '個人申報者' ELSE filer_name END AS filer_name,
    version_since
FROM core.product;
