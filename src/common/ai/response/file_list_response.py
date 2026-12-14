from pydantic import BaseModel


class FileListResponse(BaseModel):
    files: list[str]

    total: int
