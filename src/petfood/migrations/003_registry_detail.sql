-- Source ③ (registry detail): what was fetched, and the fields only it has.

-- One row per product asked for, so a backfill can resume and never asks twice.
CREATE TABLE core.detail_fetch (
    food_id        text PRIMARY KEY,
    status         text        NOT NULL CHECK (status IN ('ok', 'not_found')),
    fetched_at     timestamptz NOT NULL DEFAULT now(),
    response_bytes integer     NOT NULL,
    raw_path       text        -- relative to the data folder; NULL when not found
);

CREATE TABLE core.product_detail (
    food_id             text PRIMARY KEY REFERENCES core.detail_fetch,
    english_name        text,
    barcode             text,   -- Barcode, or CFoodID when it looks like a barcode
    cfood_id            text,   -- the filer's own product code, as written
    nutrient_type       text,   -- 1 free text, 2 table
    nutrient_table      jsonb,  -- _Nutrient rows when nutrient_type = 2
    units               jsonb,  -- FoodDataUnits
    origin_country      text,   -- ISO code, e.g. JP
    open_flag           text,
    registry_updated_at timestamptz,
    record              jsonb NOT NULL  -- _FoodDetail[0] as received
);

-- Makers and processing steps (_Oems), in the order the registry lists them.
CREATE TABLE core.product_maker (
    food_id   text    NOT NULL REFERENCES core.detail_fetch,
    seq       integer NOT NULL,
    oem_id    text,
    oem_name  text,
    step_id   text,
    step_name text,
    PRIMARY KEY (food_id, seq)
);

-- Package photos, decoded to files under the data folder.
CREATE TABLE core.product_photo (
    food_id   text    NOT NULL REFERENCES core.detail_fetch,
    seq       integer NOT NULL,
    file_name text,
    ext       text    NOT NULL,
    bytes     integer NOT NULL,
    sha256    text    NOT NULL,
    path      text    NOT NULL,  -- relative to the data folder
    PRIMARY KEY (food_id, seq)
);
CREATE INDEX product_maker_name ON core.product_maker (oem_name);
