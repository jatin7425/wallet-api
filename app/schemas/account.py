from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

MAX_BALANCE = 2**63 - 1


class DepositRequest(BaseModel):
    amount: Annotated[StrictInt, Field(gt=0, le=MAX_BALANCE)]


class AccountCreateResponse(BaseModel):
    id: UUID
    balance: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AccountBalance(BaseModel):
    id: UUID
    balance: int

    model_config = ConfigDict(from_attributes=True)
