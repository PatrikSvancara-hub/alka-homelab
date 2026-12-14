class AppException(Exception):
    """Base for all typed application exceptions.

    Subclasses declare their default `message`, `status_code`, and optional
    `headers` as class-level attributes.  All three can be overridden per-raise
    via constructor args.

    FastAPI routes raise these; the `app_exception_handler` in main.py converts
    them to JSONResponse.  Streamlit UI code catches them via
    `src.exceptions.ui_handler.show_error`.
    """

    message: str = "An error occurred."
    status_code: int = 500
    headers: dict | None = None

    def __init__(
        self,
        message: str | None = None,
        status_code: int | None = None,
        headers: dict | None = None,
    ) -> None:
        if message is not None:
            self.message = message
        if status_code is not None:
            self.status_code = status_code
        if headers is not None:
            self.headers = headers
        super().__init__(self.message)


class NotFoundException(AppException):
    """Raised when a requested resource does not exist. Maps to HTTP 404."""

    status_code = 404
    message = "Resource not found."


class ConflictException(AppException):
    """Raised on duplicate / constraint violation. Maps to HTTP 409."""

    status_code = 409
    message = "Resource already exists."


class ValidationException(AppException):
    """Raised on business rule violation. Maps to HTTP 400."""

    status_code = 400
    message = "Validation error."
