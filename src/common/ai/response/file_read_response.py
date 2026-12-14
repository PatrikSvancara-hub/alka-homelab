from pydantic import BaseModel


class FileReadResponse(BaseModel):
    path: str

    content: str

    size_bytes: int
