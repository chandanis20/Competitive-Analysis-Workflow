from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config.config import get_settings, validate_settings_or_exit
from app.middleware.exceptions import register_exception_handlers
from app.middleware.middleware import (
    request_id_middleware,
    security_headers_middleware,
    body_size_limit_middleware,
)
from app.routes import api_router


def setup_logging():
    settings = get_settings()
    log_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "app.log")

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO))
    root.addHandler(file_handler)
    root.addHandler(console_handler)


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = validate_settings_or_exit()
    setup_logging()
    logger.info("Config validated — starting up")

    # Imported for their side effect: every mapped class must exist before
    # SQLAlchemy can resolve the string names inside relationship(), e.g.
    # relationship("Customer") on RefreshToken.
    from sqlalchemy import inspect, text

    from app.helper.database import get_engine
    from app.modules.analysis.analysis_model import Analysis, AnalysisReport  # noqa: F401
    from app.modules.auth.auth_model import Customer, RefreshToken  # noqa: F401
    from app.modules.email.email_model import CustomerEmailConnection  # noqa: F401

    # Deliberately NOT create_all(). Alembic owns the schema; calling both means
    # whichever runs first wins and alembic_version is left empty, so the
    # migrations stop describing the database they are supposed to describe.
    # Verify instead, and fail loudly rather than on the first query.
    engine = get_engine()
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            missing = {"customers", "analyses", "analysis_reports", "email_connections"} - tables
            if missing:
                raise RuntimeError(
                    f"Schema is missing {sorted(missing)} — run `alembic upgrade head`"
                )
            revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except Exception as exc:
        logger.error("Database unusable at startup: %s", exc)
        raise

    logger.info("Database ready: %s, schema at revision %s", engine.dialect.name, revision)

    yield
    logger.info("Shutting down")


app = FastAPI(
    title="Competitive Analysis API",
    version="0.1.0",
    lifespan=lifespan,
)

register_exception_handlers(app)

app.middleware("http")(body_size_limit_middleware)
app.middleware("http")(security_headers_middleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().get_cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.middleware("http")(request_id_middleware)

app.include_router(api_router)


@app.get("/health", tags=["infra"])
async def health():
    return {"status": "ok"}


# The demo client is served by the API itself rather than opened from disk, so
# `docker compose up` is the whole setup and the page is same-origin with the
# API it calls. Mounted last: a mount at /ui would otherwise shadow nothing, but
# keeping it after the router makes the precedence obvious to the next reader.
# Guarded by exists() because the tests and a bare `uvicorn` run from a checkout
# without the folder must not fail at import time.
UI_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui")

if os.path.isdir(UI_DIR):
    app.mount("/ui", StaticFiles(directory=UI_DIR, html=True), name="ui")

    @app.get("/", include_in_schema=False)
    async def root_to_ui():
        return RedirectResponse("/ui/app.html")

else:  # pragma: no cover - only hit in a checkout without the ui folder

    @app.get("/", include_in_schema=False)
    async def root_to_docs():
        return RedirectResponse("/docs")
