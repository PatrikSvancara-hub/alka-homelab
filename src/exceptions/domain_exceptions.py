from src.exceptions.base import AppException


class ForbiddenException(AppException):
    """Raised when caller lacks permission for the requested operation. Maps to HTTP 403."""

    status_code = 403
    message = "Forbidden."
