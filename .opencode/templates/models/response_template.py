"""
RESPONSE MODELS TEMPLATE — Outbound DTOs
==========================================
Pattern: Response models represent ONLY outbound data returned to the client.
- Never mixed with request fields
- Suffix convention: *Response or *CollectionItemResponse
- Serialization controlled by SerializerProvider (not hardcoded here)
- Mirrors: ClientModel.cs, ClientCollectionItemModel.cs, PagedCollectionModel.cs

Rule: ❌ Never return raw dict from a route or service
      ✅ Always return a typed Response model
"""

from pydantic import BaseModel, Field, ConfigDict
from typing import Generic, TypeVar, Optional
from datetime import datetime

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Base entity response — all responses with an ID should inherit this
# Equivalent of EntityModel<T> in .NET
# ---------------------------------------------------------------------------
class EntityResponse(BaseModel):
    """
    Base for all entity responses.
    Provides the common id field.
    """

    # Pydantic v2 config — controls serialization behavior globally
    # Equivalent of JsonSerializerSettings in Newtonsoft
    model_config = ConfigDict(
        # Serialize by field name (not alias) unless explicitly aliased
        populate_by_name=True,
        # Exclude None fields from output — mirrors NullValueHandling.Ignore
        # Set to False if you want explicit nulls in the response
    )

    id: int = Field(..., description="Primary key")


# ---------------------------------------------------------------------------
# Full resource response — returned from GET /{id}
# ---------------------------------------------------------------------------
class XxxResponse(EntityResponse):
    """
    Full response model returned from GET /xxx/{id}.
    Contains all fields the client is allowed to see.
    """

    name: str
    # email: Optional[str] = None
    # description: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ---------------------------------------------------------------------------
# Collection item response — returned inside paged list
# Typically a subset of XxxResponse (lighter, for list views)
# ---------------------------------------------------------------------------
class XxxCollectionItemResponse(EntityResponse):
    """
    Lightweight response for collection items (GET /xxx).
    Only include fields needed for list display.
    """

    name: str
    # Intentionally fewer fields than XxxResponse — list performance


# ---------------------------------------------------------------------------
# Paged collection wrapper
# Equivalent of PagedCollectionModel<T> from .NET
# ---------------------------------------------------------------------------
class PagedCollectionModel(BaseModel, Generic[T]):
    """
    Generic paged response wrapper.
    Used for all paginated collection endpoints.

    Usage:
        return PagedCollectionModel[XxxCollectionItemResponse](
            values=items,
            total_items=100,
        )
    """

    values: list[T] = Field(default_factory=list, description="Items on this page")
    total_items: int = Field(..., ge=0, description="Total count across all pages")
