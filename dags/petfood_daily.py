"""Every morning: snapshot source ①, load it, fetch source ② changes, load them, report coverage,
parse nutrition of new product versions, and run the rules into the review queue.

Each task calls a step in `petfood.pipeline`; the steps are safe to run again,
so a retry or a manual re-run never duplicates data.
"""

from datetime import timedelta

import pendulum
from airflow.sdk import dag, task


@dag(
    schedule="17 6 * * *",  # 06:17 Asia/Taipei
    start_date=pendulum.datetime(2026, 12, 14, tz="Asia/Taipei"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["petfood"],
    doc_md=__doc__,
)
def petfood_daily():
    # the MOA servers have gone down for hours at night: retry fetches for about 2 hours
    fetch_retries = {"retries": 4, "retry_delay": timedelta(minutes=30)}

    @task(**fetch_retries)
    def fetch_open() -> dict:
        from petfood import pipeline

        return pipeline.fetch_open(pipeline.data_root(), pipeline.today())

    @task
    def load_open(fetched: dict) -> dict:
        from petfood import pipeline

        return pipeline.load_open_snapshot(fetched["snapshot"])

    @task(pool="petfood_registry", **fetch_retries)
    def fetch_list() -> dict:
        from petfood import pipeline

        return pipeline.fetch_list(pipeline.data_root())

    @task
    def load_list(fetched: dict) -> dict:
        from petfood import pipeline

        return pipeline.load_list_run(fetched["run"])

    @task
    def report_coverage() -> dict:
        from petfood import pipeline

        return pipeline.report_coverage(pipeline.data_root(), pipeline.today())

    @task
    def parse_nutrition() -> dict:
        from petfood import pipeline

        return pipeline.parse_nutrition()

    @task
    def run_rules() -> dict:
        from petfood import pipeline

        return pipeline.run_rules(pipeline.data_root(), pipeline.today())

    # ① and ② go one after the other: never two requests to MOA at the same time
    opened = load_open(fetch_open())
    listed = fetch_list()
    opened >> listed
    loaded_list = load_list(listed)
    loaded_list >> report_coverage()
    parsed = parse_nutrition()
    opened >> parsed
    [parsed, loaded_list] >> run_rules()


petfood_daily()
