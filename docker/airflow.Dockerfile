# Airflow with the petfood package installed, so DAG tasks can import it.
FROM apache/airflow:3.2.1

COPY --chown=airflow:root pyproject.toml README.md /opt/petfood/
COPY --chown=airflow:root src /opt/petfood/src

# --no-deps keeps Airflow's own pinned httpx; psycopg 3 is the one thing missing.
RUN pip install --no-cache-dir --no-deps /opt/petfood "psycopg[binary]==3.3.10"
