"""Local product prototype: `uv run petfood serve`, then open http://127.0.0.1:8000.

Server-rendered HTML (FastAPI + Jinja2). Each request opens its own short
connection: fine for one person on one machine, and nothing to clean up.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from petfood import catalog, db

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


def create_app(conninfo: str | None = None) -> FastAPI:
    app = FastAPI(title="petfood-tw", docs_url=None, redoc_url=None, openapi_url=None)

    def page(request: Request, name: str, status: int = 200, **ctx) -> HTMLResponse:
        with db.connect(conninfo) as conn:
            ctx.setdefault("data_date", catalog.data_date(conn))
        ctx |= {"disclaimer": catalog.DISCLAIMER, "license_url": catalog.LICENSE_URL,
                "dataset_id": catalog.DATASET_ID}  # fmt: skip
        return TEMPLATES.TemplateResponse(request, name, ctx, status_code=status)

    @app.get("/", response_class=HTMLResponse)
    def search_page(
        request: Request,
        q: str = "",
        species: str = "",
        item_type: str = "",
        page_no: int = Query(1, alias="page", ge=1),
    ):
        with db.connect(conninfo) as conn:
            result = catalog.search(conn, q, species, item_type, page_no)
            types = catalog.item_types(conn)
        return page(
            request,
            "search.html",
            q=q,
            species=species,
            item_type=item_type,
            species_label=catalog.SPECIES_LABEL,
            item_types=types,
            result=result,
        )

    @app.get("/food/{food_id}", response_class=HTMLResponse)
    def product_page(request: Request, food_id: str):
        with db.connect(conninfo) as conn:
            data = catalog.product(conn, food_id)
        if data is None:
            return page(request, "not_found.html", status=404, food_id=food_id)
        return page(request, "product.html", **data)

    return app
