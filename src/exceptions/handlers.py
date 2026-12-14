"""
FastAPI exception handlers — shared by every app entry point.

Maps domain exceptions to a typed ``ErrorModel`` response and logs the
offending request. Apps register the handlers via
``register_exception_handlers(app)``; no app-local handler code remains.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.common.api.shared.error_model import ErrorModel
from src.exceptions.base import (
    AppException,
    ConflictException,
    NotFoundException,
    ValidationException,
)
from src.exceptions.domain_exceptions import ForbiddenException
from src.utils.serialization.serializer_provider import SerializerProvider

logger = logging.getLogger(__name__)


def _build_error_response(request: Request, exc: AppException) -> JSONResponse:
    """Render an ``AppException`` as the standard ``ErrorModel`` JSON envelope.

    The handler-supplied ``request`` is used for structured logging so every
    failure is correlated with the route that produced it.
    """
    logger.warning(
        "%s %s -> %d %s: %s",
        request.method,
        request.url.path,
        exc.status_code,
        type(exc).__name__,
        exc.message,
    )
    error = ErrorModel(status_code=exc.status_code, message=exc.message)
    return JSONResponse(
        status_code=exc.status_code,
        content=SerializerProvider.to_dict(error),
        headers=exc.headers,
    )


async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    """Catch-all handler for any ``AppException`` subclass."""
    return _build_error_response(request, exc)


async def not_found_exception_handler(request: Request, exc: NotFoundException) -> JSONResponse:
    return _build_error_response(request, exc)


async def conflict_exception_handler(request: Request, exc: ConflictException) -> JSONResponse:
    return _build_error_response(request, exc)


async def validation_exception_handler(request: Request, exc: ValidationException) -> JSONResponse:
    return _build_error_response(request, exc)


async def forbidden_exception_handler(request: Request, exc: ForbiddenException) -> JSONResponse:
    return _build_error_response(request, exc)


def register_exception_handlers(app: FastAPI) -> None:
    """Register every domain exception handler on the given FastAPI app.

    Subclass handlers are registered before the base ``AppException`` handler
    so FastAPI dispatches to the most specific match. Apps call this once
    inside ``create_app()`` instead of defining handlers inline.
    """
    app.add_exception_handler(NotFoundException, not_found_exception_handler)
    app.add_exception_handler(ConflictException, conflict_exception_handler)
    app.add_exception_handler(ValidationException, validation_exception_handler)
    app.add_exception_handler(ForbiddenException, forbidden_exception_handler)
    app.add_exception_handler(AppException, app_exception_handler)
