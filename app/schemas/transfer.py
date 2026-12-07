from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt

MAX_TRANSFER_AMOUNT = 2**63 - 1


class TransferRequest(BaseModel):
    from_account_id: UUID
    to_account_id: UUID
    amount: Annotated[StrictInt, Field(gt=0, le=MAX_TRANSFER_AMOUNT)]


class TransferResponse(BaseModel):
    transaction_id: UUID
    from_account_id: UUID
    to_account_id: UUID
    amount: int
    status: Literal["completed"]
