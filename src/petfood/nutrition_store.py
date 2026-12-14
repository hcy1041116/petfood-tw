"""Parse the nutrition text of current product versions and store the numbers.

A version is parsed once per parser version: new versions (from a snapshot
that changed a product) get parsed, and bumping `nutrition.PARSER_VERSION`
re-parses everything. `rank = 1` marks the value to use for each nutrient.
"""

import psycopg

from petfood import nutrition


def parse_current(conn: psycopg.Connection) -> dict:
    todo = conn.execute(
        """
        SELECT pv.version_id, pv.food_id, pv.record ->> 'fnut'
          FROM core.product_version pv
          LEFT JOIN core.nutrition_parse np USING (version_id)
         WHERE pv.is_current
           AND (np.version_id IS NULL OR np.parser_version <> %s)
        """,
        (nutrition.PARSER_VERSION,),
    ).fetchall()
    n_values = 0
    with conn.transaction():
        conn.execute(
            "DELETE FROM core.nutrition_parse WHERE version_id = ANY(%s)",
            ([v for v, _, _ in todo],),
        )
        with conn.cursor().copy(
            "COPY core.nutrition_parse (version_id, food_id, parser_version, n_values) FROM STDIN"
        ) as copy:
            parsed = []
            for version_id, food_id, text in todo:
                values = nutrition.parse(text)
                parsed.append((version_id, values))
                copy.write_row((version_id, food_id, nutrition.PARSER_VERSION, len(values)))
        with conn.cursor().copy(
            "COPY core.nutrient_value (version_id, seq, nutrient, value, unit, bound, basis,"
            " serving_g, per_100g, raw, rank) FROM STDIN"
        ) as copy:
            for version_id, values in parsed:
                chosen = {id(n) for n in nutrition.best(values).values()}
                for seq, n in enumerate(values, start=1):
                    copy.write_row(
                        (
                            version_id,
                            seq,
                            n.key,
                            n.value,
                            n.unit,
                            n.bound,
                            n.basis,
                            n.serving_g,
                            n.per_100g,
                            n.raw,
                            1 if id(n) in chosen else 2,
                        )
                    )
                    n_values += 1
    return {"parsed": len(todo), "values": n_values}
