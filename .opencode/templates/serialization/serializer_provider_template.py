"""
SERIALIZER PROVIDER TEMPLATE — Centralized Serialization / Deserialization
===========================================================================
Pattern: All serialization is centralized in one place.
- No layer in the application serializes manually (json.dumps(...) is FORBIDDEN in business code)
- Handles: datetime formats, None/null behavior, field aliasing, custom types
- Mirrors: SerializerSettings.cs + Newtonsoft JSON configuration in Installer.cs

Rule: ❌ json.dumps({"key": value}) — never in service, controller, or repository
      ✅ Always let the serializer provider / Pydantic model_config handle it

Equivalent of:
    options.SerializerSettings.NullValueHandling = NullValueHandling.Ignore;
    options.SerializerSettings.DateFormatHandling = DateFormatHandling.IsoDateFormat;
    options.UseCamelCasing(false);
"""

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict

# ---------------------------------------------------------------------------
# Global Pydantic model config — apply via inheritance or model_config
# All response and shared models should use this config (or inherit from AppBaseModel)
# ---------------------------------------------------------------------------
APP_MODEL_CONFIG = ConfigDict(
    # Serialize datetime as ISO 8601 string — mirrors IsoDateFormat
    # Pydantic handles this automatically for datetime fields
    # Custom serialization of datetime → UTC ISO string handled below
    # Use Python field names in JSON output (snake_case)
    # If API must output camelCase: set alias_generator=to_camel and populate_by_name=True
    populate_by_name=True,
    # Exclude None from JSON output — mirrors NullValueHandling.Ignore
    # To include nulls explicitly: remove this line
    # NOTE: Pydantic v2 uses `model_dump(exclude_none=True)` — see AppBaseModel below
    # Validate on assignment (useful for state machine pattern)
    validate_assignment=True,
)


# ---------------------------------------------------------------------------
# AppBaseModel — base class for all models that use the centralized config
# Provides consistent serialization across all response/shared models
# ---------------------------------------------------------------------------
class AppBaseModel(BaseModel):
    """
    Base model for all application DTOs.
    Inherit from this instead of pydantic.BaseModel to get consistent serialization.
    """

    model_config = APP_MODEL_CONFIG

    def to_json(self) -> str:
        """
        Serialize to JSON string via the provider — do NOT call json.dumps() directly.
        Equivalent of JsonConvert.SerializeObject(model) in .NET.
        """
        return SerializerProvider.serialize(self)

    @classmethod
    def from_json(cls, data: str) -> "AppBaseModel":
        """
        Deserialize from JSON string via the provider.
        Equivalent of JsonConvert.DeserializeObject<T>(json) in .NET.
        """
        return cls.model_validate_json(data)


# ---------------------------------------------------------------------------
# Custom JSON encoder — handles types Pydantic doesn't serialize by default
# ---------------------------------------------------------------------------
class AppJsonEncoder(json.JSONEncoder):
    """
    Custom encoder for types not natively handled by json.dumps.
    Used only when Pydantic serialization is not applicable (e.g. logging, caching).
    """

    def default(self, obj: Any) -> Any:
        if isinstance(obj, datetime):
            # Always serialize datetime as UTC ISO 8601
            if obj.tzinfo is None:
                obj = obj.replace(tzinfo=timezone.utc)
            return obj.isoformat()

        if isinstance(obj, date):
            return obj.isoformat()

        if isinstance(obj, Decimal):
            # Mirrors: Newtonsoft handles Decimal as string to avoid precision loss
            return str(obj)

        if isinstance(obj, Enum):
            return obj.value

        return super().default(obj)


# ---------------------------------------------------------------------------
# SerializerProvider — the single entry point for all serialization
# ---------------------------------------------------------------------------
class SerializerProvider:
    """
    Centralized serialization/deserialization.
    No other layer should serialize directly.

    Equivalent of:
        JsonConvert.DefaultSettings = () => options.SerializerSettings;
    """

    @staticmethod
    def serialize(model: BaseModel) -> str:
        """
        Serialize a Pydantic model to JSON string.
        - Excludes None fields (mirrors NullValueHandling.Ignore)
        - Serializes datetime as ISO 8601 UTC
        - Serializes Enum by value
        """
        return model.model_dump_json(
            exclude_none=True,  # Mirrors NullValueHandling.Ignore
            by_alias=False,  # Use Python field names (change to True if camelCase aliases used)
        )

    @staticmethod
    def deserialize(data: str | bytes, model_class: type[BaseModel]) -> BaseModel:
        """
        Deserialize JSON string to a Pydantic model.
        Equivalent of JsonConvert.DeserializeObject<T>(json).
        """
        return model_class.model_validate_json(data)

    @staticmethod
    def to_dict(model: BaseModel) -> dict[str, Any]:
        """
        Convert model to dict (useful for logging, caching, etc.).
        """
        return model.model_dump(
            exclude_none=True,
            by_alias=False,
        )

    @staticmethod
    def serialize_raw(data: Any) -> str:
        """
        Serialize arbitrary data (dicts, lists) that is NOT a Pydantic model.
        Use ONLY for infrastructure concerns (caching, logging) — NEVER in business logic.
        """
        return json.dumps(data, cls=AppJsonEncoder, ensure_ascii=False)


# ---------------------------------------------------------------------------
# FastAPI app-level JSON response configuration
# Apply this in your FastAPI app setup — equivalent of Newtonsoft in Installer.cs
# ---------------------------------------------------------------------------
def configure_json_serialization() -> dict[str, Any]:
    """
    Returns FastAPI/Starlette JSON response configuration.
    Call this when setting up the FastAPI app.

    Usage:
        from fastapi.responses import JSONResponse
        from fastapi.encoders import jsonable_encoder

        # Or configure via ORJSONResponse for performance:
        app = FastAPI(default_response_class=ORJSONResponse)
    """
    return {
        # Mirrors: options.SerializerSettings.NullValueHandling = NullValueHandling.Ignore
        "exclude_none": True,
        # Mirrors: options.SerializerSettings.DateFormatHandling = IsoDateFormat
        # Pydantic handles datetime → ISO 8601 automatically
    }
