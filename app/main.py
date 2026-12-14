"""FastAPI application factory with lifespan management, CORS, error handlers, and static mount."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.deps import AlertHub
from app.routes_cases import router as cases_router
from app.routes_core import router as core_router
from app.routes_live import router as live_router
from core.config import ARTIFACTS_DIR, DB_PATH, WEB_DIR
from core.engine import Engine
from core.uploads import UploadManager


def create_app(
    artifacts_dir: str | Path = ARTIFACTS_DIR,
    db_path: str | Path = DB_PATH,
    web_dir: str | Path = WEB_DIR,
) -> FastAPI:
    """Create and configure a MuleGraph FastAPI application instance."""
    art_path = Path(artifacts_dir)
    db_file = Path(db_path)
    static_dir = Path(web_dir)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        hub = AlertHub()
        hub.set_loop(asyncio.get_running_loop())
        engine = Engine(artifacts_dir=art_path, db_path=db_file)
        engine.set_alert_callback(hub.notify_from_thread)
        engine.set_tx_callback(lambda items: hub.notify_event_from_thread({"type": "tx", "items": items}))
        engine.load()
        upload_mgr = UploadManager(temp_dir=db_file.parent / "uploads_tmp")
        upload_mgr.cleanup_stale()
        application.state.hub = hub
        application.state.engine = engine
        application.state.upload_manager = upload_mgr
        try:
            yield
        finally:
            upload_mgr.cleanup_stale()
            hub.set_loop(None)
            engine.close()

    application = FastAPI(
        title="MuleGraph Intelligence",
        description="Enterprise AI-powered financial network intelligence and mule-ring investigation platform.",
        version="2.0.0",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": f"Internal error: {type(exc).__name__}"})

    # Register all /api and /ws routes BEFORE mounting StaticFiles at "/"
    application.include_router(core_router)
    application.include_router(live_router)
    application.include_router(cases_router)

    if static_dir.exists():
        application.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return application


app = create_app()
