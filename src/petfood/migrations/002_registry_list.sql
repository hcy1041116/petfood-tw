-- Source ② (registry list): run log and the latest listing per product.

CREATE TABLE raw.list_run (
    run_id    text PRIMARY KEY,
    manifest  jsonb       NOT NULL,
    rows      integer     NOT NULL,
    upserted  integer     NOT NULL,
    loaded_at timestamptz NOT NULL DEFAULT now()
);

-- One row per food_id: the newest listing seen. Updated only by a newer UpdateDate.
CREATE TABLE core.registry_listing (
    food_id           text PRIMARY KEY,
    food_name         text,
    company_id        text,
    company_name      text,
    company_type      text,
    open_flag         text,
    item_type         text,
    source_type       text,
    food_status       text,
    updated_at        timestamptz NOT NULL,
    record            jsonb       NOT NULL,
    first_run_id      text        NOT NULL,
    last_run_id       text        NOT NULL,
    last_full_run_id  text
);
CREATE INDEX registry_listing_updated_at ON core.registry_listing (updated_at);

-- Current products with their registry status. Listing columns are NULL when
-- the product is not (yet) in the registry list.
CREATE VIEW core.product_enriched AS
SELECT p.*,
       r.open_flag,
       r.updated_at AS registry_updated_at,
       r.company_id
FROM core.product p
LEFT JOIN core.registry_listing r USING (food_id);
