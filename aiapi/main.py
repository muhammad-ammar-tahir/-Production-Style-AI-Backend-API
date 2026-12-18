"""Application factory: wire dependencies, offline API docs, middleware and routers."""
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session
from starlette.datastructures import Headers, MutableHeaders

from .config import Settings, get_settings
from .db import init_db, make_engine
from .errors import install_error_handlers
from .logging_setup import setup_logging
from .providers import build_provider
from .repo import Repo
from .routers import auth, documents, health, jobs, questions
from .security import RateLimiter
from .schemas import ErrorOut

log = logging.getLogger("api")


class RequestContextMiddleware:
    """Bound actual request bytes (including chunked bodies), add IDs and safe access logs."""

    def __init__(self, app, max_body_bytes: int):
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        rid = uuid.uuid4().hex[:8]
        scope.setdefault("state", {})["request_id"] = rid
        headers = Headers(scope=scope)
        started = False

        async def send_with_id(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                out = MutableHeaders(scope=message)
                out["X-Request-ID"] = rid
                out["X-Content-Type-Options"] = "nosniff"
                if scope["path"].startswith("/v1/"):
                    out["Cache-Control"] = "no-store"
                # Use route templates, not the raw path supplied by a caller.
                route = getattr(scope.get("route"), "path", "unmatched")
                log.info("%s %s -> %s", scope["method"], route, message["status"],
                         extra={"request_id": rid})
            await send(message)

        async def reject(status, code, message):
            response = JSONResponse(status_code=status, content={
                "error": {"code": code, "message": message, "request_id": rid}
            })
            await response(scope, receive, send_with_id)

        try:
            declared = int(headers.get("content-length", "0"))
            if declared < 0:
                raise ValueError
        except ValueError:
            return await reject(400, "BAD_CONTENT_LENGTH", "Invalid Content-Length")
        if declared > self.max_body_bytes:
            return await reject(413, "BODY_TOO_LARGE", "Request body is too large")

        # Read the body in bounded chunks before routing. Limit applies even when the
        # client omits or understates Content-Length.
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if len(body) + len(message.get("body", b"")) > self.max_body_bytes:
                return await reject(413, "BODY_TOO_LARGE", "Request body is too large")
            body.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_body():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        try:
            await self.app(scope, replay_body, send_with_id)
        except Exception as exc:
            if started:
                raise  # Never try sending a second response after streaming starts.
            log.error("unhandled request failure: %s", type(exc).__name__, extra={"request_id": rid})
            await reject(500, "INTERNAL_ERROR", "Something went wrong on our side.")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(app.state.engine)
        with Session(app.state.engine) as session:
            stale = Repo(session).fail_stale_jobs()
        if stale:
            log.info("marked %d interrupted jobs as failed", stale)
        try:
            yield
        finally:
            app.state.engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        description=("Document-grounded Q&A, secure uploads and asynchronous reports. "
                     "Authorize using a classroom API key or a short-lived bearer token."),
    )
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.provider = build_provider(settings)
    app.state.limiter = RateLimiter(settings.rate_limit_per_minute)

    app.add_middleware(RequestContextMiddleware, max_body_bytes=settings.max_body_bytes)
    app.add_middleware(
        CORSMiddleware, allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["X-API-Key", "Content-Type", "Authorization", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    install_error_handlers(app)
    app.include_router(health.router)
    for router in (auth.router, questions.router, documents.router, jobs.router):
        app.include_router(router, prefix="/v1", responses={
            401: {"model": ErrorOut, "description": "Invalid or missing credentials"},
            403: {"model": ErrorOut, "description": "Role not permitted"},
            422: {"model": ErrorOut, "description": "Validation error"},
            429: {"model": ErrorOut, "description": "Rate limit exceeded"},
        })

    # Local licensed Swagger assets work without a CDN or internet connection.
    app.mount("/static/swagger", StaticFiles(directory=Path(__file__).parent / "static" / "swagger"), name="swagger-assets")

    @app.get("/docs", include_in_schema=False)
    async def docs(request: Request):
        root = request.scope.get("root_path", "").rstrip("/")
        return get_swagger_ui_html(
            openapi_url=root + app.openapi_url,
            title=f"{settings.app_name} — Swagger UI",
            swagger_js_url=root + "/static/swagger/swagger-ui-bundle.js",
            swagger_css_url=root + "/static/swagger/swagger-ui.css",
            swagger_favicon_url=root + "/static/swagger/favicon-32x32.png",
            swagger_ui_parameters={"persistAuthorization": False, "displayRequestDuration": True,
                                   "docExpansion": "list", "validatorUrl": None},
        )

    return app


app = create_app()
