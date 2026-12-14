from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

APP_MODEL_CONFIG = ConfigDict(
    populate_by_name=True,
    validate_assignment=True,
)


class AppBaseModel(BaseModel):
    model_config = APP_MODEL_CONFIG

    def to_json(self) -> str:
        return SerializerProvider.serialize(self)

    @classmethod
    def from_json(cls, data: str | bytes) -> AppBaseModel:
        return cls.model_validate_json(data)


class SerializerProvider:
    @staticmethod
    def serialize(model: BaseModel) -> str:
        return model.model_dump_json(exclude_none=True, by_alias=False)

    @staticmethod
    def deserialize(data: str | bytes, model_class: type[BaseModel]) -> BaseModel:
        return model_class.model_validate_json(data)

    @staticmethod
    def to_dict(model: BaseModel) -> dict[str, Any]:
        return model.model_dump(exclude_none=True, by_alias=False)
