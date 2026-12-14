from pydantic import BaseModel, ConfigDict


class AppBaseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class AppRequest(AppBaseModel):
    """Base for all request (input) schemas."""

    pass


class AppResponse(AppBaseModel):
    """Base for all response (output) schemas."""

    pass
