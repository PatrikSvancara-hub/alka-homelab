from pydantic import BaseModel


class FileWriteRequest(BaseModel):
    path: str

    content: str

    working_directory: str

    create_backup: bool = True
