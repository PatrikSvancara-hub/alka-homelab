from pydantic import Field

from src.utils.serialization.serializer_provider import AppBaseModel


class ErrorModel(AppBaseModel):
    status_code: int = Field(..., description="HTTP status code of the error.")

    message: str = Field(..., description="Human-readable error message.")

    details: list[str] | None = Field(default=None, description="Field-level error details.")
