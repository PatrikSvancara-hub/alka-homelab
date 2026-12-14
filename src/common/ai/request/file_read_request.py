from pydantic import BaseModel


class FileReadRequest(BaseModel):
    path: str

    working_directory: str
