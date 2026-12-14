from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str = "ok"

    version: str

    system: str | None = None
