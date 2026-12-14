from pydantic import BaseModel


class ApprovalRequest(BaseModel):
    call_id: str

    approved: bool = True
