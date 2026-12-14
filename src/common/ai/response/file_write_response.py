from pydantic import BaseModel


class FileWriteResponse(BaseModel):
    status: str

    path: str

    bytes_written: int

    backup_created: bool = False
