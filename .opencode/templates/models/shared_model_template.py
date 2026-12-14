"""
SHARED MODELS TEMPLATE — Bidirectional / Common DTOs
=====================================================
Pattern: Shared models are used in both directions (in + out) OR are
         infrastructure models used across multiple layers.
- Suffix convention: *Model (e.g. IdModel, PagedCollectionModel, ErrorModel)
- Not domain-specific — belongs in a common/shared package

When to use a shared model vs separate request/response:
  - IdModel: returned after creation, also used in references → shared
  - ErrorModel: global error envelope → shared
  - PagedCollectionModel: pagination wrapper → shared Generic
  - XxxModel: if input == output exactly AND this is intentional → shared (rare)
"""

from pydantic import BaseModel, Field
from typing import Generic, TypeVar, Optional

T = TypeVar("T")


# ---------------------------------------------------------------------------
# IdModel — returned from POST endpoints after creation
# ---------------------------------------------------------------------------
class IdModel(BaseModel):
    """
    Minimal model returned after resource creation.
    Mirrors: IdModel.cs — { Id: int }
    """

    id: int = Field(..., description="ID of the newly created resource")


# ---------------------------------------------------------------------------
# PagedCollectionModel — paged list wrapper (re-exported from shared)
# Defined here so it is importable from shared_model_template
# ---------------------------------------------------------------------------
class PagedCollectionModel(BaseModel, Generic[T]):
    """
    Generic paged response wrapper.
    """

    values: list[T] = Field(default_factory=list)
    total_items: int = Field(..., ge=0)


# ---------------------------------------------------------------------------
# ErrorModel — standardized error response envelope
# Equivalent of the ProblemDetails / ValidationProblemDetails pattern
# Returned by the global exception handler middleware
# ---------------------------------------------------------------------------
class ErrorModel(BaseModel):
    """
    Global error response shape.
    All HTTP error responses use this model — never return raw strings.
    """

    status_code: int
    message: str
    details: Optional[list[str]] = None  # Field-level validation errors


# ---------------------------------------------------------------------------
# Example: NameValueModel — generic key-value pair for dropdowns/lookups
# ---------------------------------------------------------------------------
class NameValueModel(BaseModel):
    """
    Generic name/value pair. Used for lookup lists, enums as options, etc.
    """

    id: int
    name: str
