"""Application factory: wiring, error handling and security headers.

Run with: uvicorn app.main:create_app --factory
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import anthropic
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app.agent.live import create_client
from app.agent.types import AgentError
from app.api.routes import router
from app.config import Settings, get_settings
from app.db.session import ensure_database, read_only_engine
from app.rate_limit import RollingLimit
from app.services.errors import DomainError, NotFoundError

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"

# Far above any valid request. Turned away before the body is read into memory.
MAX_BODY_BYTES = 1_000_000

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
}


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_database(settings.database_path)
        app.state.engine = read_only_engine(settings.database_path)
        app.state.client = None
        if settings.mode == "live":
            try:
                app.state.client = create_client(settings)
            except anthropic.AnthropicError:
                logger.exception("Live mode is on but the Claude client could not be created")
        logger.info("Started in %s mode", settings.mode)
        yield
        app.state.engine.dispose()
        if app.state.client:
            app.state.client.close()

    app = FastAPI(
        title="Mersey Freight AI Ops Assistant",
        description="Fictional data. Read-only analytics, invoice matching and email drafting.",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.live_limit = RollingLimit(settings.live_requests_per_hour, window_seconds=3600)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        declared = request.headers.get("content-length", "")
        response: Response
        if declared.isdecimal() and int(declared) > MAX_BODY_BYTES:
            response = _error(413, "too_large", "The request is too large.")
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            # Swagger UI loads its assets from a CDN, so /docs alone goes without the CSP.
            if name != "Content-Security-Policy" or request.url.path != "/docs":
                response.headers[name] = value
        return response

    @app.exception_handler(AgentError)
    def on_agent_error(_: Request, exc: AgentError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(DomainError)
    def on_domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return _error(404 if isinstance(exc, NotFoundError) else 422, "invalid_request", str(exc))

    @app.exception_handler(RequestValidationError)
    def on_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        field = ".".join(str(part) for part in first["loc"][1:]) or "request"
        return _error(422, "invalid_request", f"{field}: {first['msg']}")

    @app.exception_handler(HTTPException)
    def on_http_error(_: Request, exc: HTTPException) -> JSONResponse:
        code = "rate_limited" if exc.status_code == 429 else "http_error"
        return _error(exc.status_code, code, str(exc.detail))

    app.include_router(router)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
