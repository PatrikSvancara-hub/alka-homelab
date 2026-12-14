"""
REQUEST MODELS TEMPLATE — Inbound DTOs
========================================
Pattern: Request models represent ONLY inbound data from the client.
- Never mixed with response fields
- Suffix convention: *Request or *CreateRequest, *UpdateRequest, *FilterRequest
- Validated via Pydantic — equivalent of DataAnnotations in .NET
- Mirrors: ClientCreateModel.cs, ClientCollectionSearchFilterModel.cs

Rule: ❌ Never use raw dict from request body directly in service/repository
      ✅ Always bind to a typed Request model
"""

from pydantic import BaseModel, Field, field_validator
from typing import Optional


# ---------------------------------------------------------------------------
# Base filter model for paginated collections
# Equivalent of CollectionFilterModel / CollectionSearchFilterModel
# ---------------------------------------------------------------------------
class CollectionFilterRequest(BaseModel):
    """Base pagination + search parameters. Inherit for domain-specific filters."""

    page: int = Field(default=1, ge=1, description="Page number (1-based)")
    page_size: int = Field(default=20, ge=1, le=200, description="Items per page")
    sort_key: Optional[str] = Field(default=None, description="Field name to sort by")
    sort_desc: bool = Field(default=False, description="Sort descending if True")
    search_value: Optional[str] = Field(default=None, description="Free-text search")


# ---------------------------------------------------------------------------
# Domain-specific filter — extend CollectionFilterRequest
# ---------------------------------------------------------------------------
class XxxCollectionFilterRequest(CollectionFilterRequest):
    """
    Filter for Xxx collection endpoint.
    Add domain-specific filter fields here.
    """

    # Example domain filter fields:
    # is_active: Optional[bool] = None
    # category_id: Optional[int] = None
    pass


# ---------------------------------------------------------------------------
# Create request — fields required for creation
# ---------------------------------------------------------------------------
class XxxCreateRequest(BaseModel):
    """
    Inbound DTO for POST /xxx.
    Contains only fields that a client is allowed to set on creation.
    """

    name: str = Field(
        ...,  # Required — equivalent of [Required]
        min_length=1,
        max_length=255,
        description="Display name of Xxx",
    )
    # email: EmailStr = Field(..., description="Contact email")
    # description: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Name must not be blank")
        return v.strip()


# ---------------------------------------------------------------------------
# Update request — may differ from create (e.g. partial fields, different rules)
# ---------------------------------------------------------------------------
class XxxUpdateRequest(BaseModel):
    """
    Inbound DTO for PUT /xxx/{id}.
    If update fields differ from create fields, keep them separate.
    If identical, XxxUpdateRequest = XxxCreateRequest (or inherit).
    """

    name: str = Field(..., min_length=1, max_length=255)
    # Optional fields for partial updates can be None with default
    # description: Optional[str] = Field(default=None, max_length=1000)
