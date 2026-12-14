"""Every hour, if it is a weeknight (19:00-08:00) or a weekend: fetch details for up to
300 products from the registry (source ③): English name, makers, package photo.

Runs in the `petfood_registry` pool (1 slot) with the daily list fetch, so the
registry never gets two requests at once. Outside the allowed hours the task is
skipped without sending anything.
"""

from datetime import datetime

import pendulum
from airflow.sdk import dag, task
from airflow.sdk.exceptions import AirflowSkipException

LIMIT = 300  # about 20 minutes at one request every 3-4 seconds


@dag(
    schedule="23 * * * *",
    start_date=pendulum.datetime(2026, 12, 14, tz="Asia/Taipei"),
    catchup=False,
    max_active_runs=1,
    tags=["petfood"],
    doc_md=__doc__,
)
def petfood_detail_backfill():
    @task(pool="petfood_registry")
    def backfill() -> dict:
        from petfood import pipeline, registry_detail

        if not registry_detail.in_window(datetime.now(registry_detail.TAIPEI)):
            raise AirflowSkipException("outside the allowed hours")
        return pipeline.backfill_detail(pipeline.data_root(), LIMIT)

    backfill()


petfood_detail_backfill()
