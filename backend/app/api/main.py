"""FastAPI application: request IDs, structured logs and the spec's error envelope."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.errors import ApiError
from app.api.protect import ProtectMiddleware
from app.api.routes import router
from app.core.config import get_settings
from app.core.logging import configure_logging, log, request_id_var
from app.llm.base import AllProvidersUnavailableError
from app.retrieval.embeddings import EmbedderUnavailableError
from app.retrieval.vectorstore import VectorStoreError

logger = logging.getLogger("app.api")
_CODES = {400: "invalid_input", 404: "not_found", 422: "schema_error", 429: "rate_limited",
          500: "internal_error", 503: "unavailable"}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={
        "code": _CODES.get(status, "error"), "message": message,
        "trace_id": request_id_var.get()})


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="RaceControl AI", version="0.1.0",
                  description="Independent F1 regulatory intelligence. Not an official FIA "
                              "service; always verify against the original documents.")
    # Middleware order: the last added runs first. ProtectMiddleware sits inside CORS so
    # that rate-limit and size errors still carry CORS headers the browser can read.
    app.add_middleware(ProtectMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=get_settings().origins,
                       allow_methods=["GET", "POST"],
                       allow_headers=["content-type", "x-request-id", "x-admin-token"],
                       expose_headers=["x-request-id", "retry-after"], max_age=600)

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        token = request_id_var.set(rid[:64])
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["x-request-id"] = rid[:64]
        log(logger, logging.INFO, "request", method=request.method, path=request.url.path,
            status=response.status_code, ms=round((time.perf_counter() - start) * 1000, 1),
            request_id=rid[:64])
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={
            "code": exc.code, "message": exc.message, "trace_id": request_id_var.get()})

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        # Never return internals (or anything a request carried) in an error body.
        log(logger, logging.ERROR, "unhandled error", error_type=type(exc).__name__)
        return _error(500, "Internal error. Quote the trace id if you report it.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []))
        return _error(422, f"{loc}: {first.get('msg', 'invalid request')}")

    @app.exception_handler(AllProvidersUnavailableError)
    async def llm_unavailable(_: Request, exc: AllProvidersUnavailableError) -> JSONResponse:
        # Quota exhaustion or outage on every provider: a clear, retryable 503, with no
        # provider internals or keys in the message.
        resp = JSONResponse(status_code=503, content={
            "code": "llm_unavailable",
            "message": "The language model is temporarily unavailable (quota or outage). "
                       "Evidence retrieval still works; try again later.",
            "trace_id": request_id_var.get()})
        if exc.retry_after:
            resp.headers["retry-after"] = str(max(1, int(exc.retry_after)))
        return resp

    @app.exception_handler(VectorStoreError)
    @app.exception_handler(EmbedderUnavailableError)
    async def index_unavailable(_: Request, exc: Exception) -> JSONResponse:
        log(logger, logging.ERROR, "retrieval unavailable", error=str(exc)[:200])
        return JSONResponse(status_code=503, content={
            "code": "index_unavailable",
            "message": "The search index is unavailable (vector store or embedding model). "
                       "Try again later.",
            "trace_id": request_id_var.get()})

    app.include_router(router)
    return app


app = create_app()
