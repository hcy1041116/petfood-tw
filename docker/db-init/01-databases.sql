-- Runs once, when the data volume is first created.
CREATE DATABASE petfood_test OWNER petfood;  -- used by pytest
CREATE DATABASE airflow OWNER petfood;       -- Airflow metadata (slice 4)
