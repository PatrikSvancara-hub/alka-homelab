from pydantic import BaseModel


class FileListRequest(BaseModel):
    working_directory: str

    pattern: str = "**/*"

    max_results: int = 100
