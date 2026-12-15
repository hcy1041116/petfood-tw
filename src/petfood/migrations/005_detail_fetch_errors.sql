-- A product whose detail could not be stored is recorded as 'error' with the
-- reason, so one bad record never blocks the backfill queue (2026-12-16).
ALTER TABLE core.detail_fetch DROP CONSTRAINT detail_fetch_status_check;
ALTER TABLE core.detail_fetch
    ADD CONSTRAINT detail_fetch_status_check CHECK (status IN ('ok', 'not_found', 'error')),
    ADD COLUMN error text;
