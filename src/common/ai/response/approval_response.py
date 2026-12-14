from pydantic import BaseModel


class ApprovalResponse(BaseModel):
    status: str

    call_id: str
