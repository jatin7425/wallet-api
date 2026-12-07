from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection import get_session
from app.schemas.account import AccountBalance, AccountCreateResponse, DepositRequest
from app.services.account import (
    AccountBalanceOverflowError,
    AccountNotFoundError,
    create_account,
    deposit,
    get_account,
)

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.post("", response_model=AccountCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_account_endpoint(session: AsyncSession = Depends(get_session)) -> AccountCreateResponse:
    account = await create_account(session)
    return AccountCreateResponse.model_validate(account)


@router.post("/{account_id}/deposit", response_model=AccountBalance)
async def deposit_endpoint(
    account_id: UUID,
    request: DepositRequest,
    session: AsyncSession = Depends(get_session),
) -> AccountBalance:
    try:
        account = await deposit(session, account_id, request.amount)
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found") from exc
    except AccountBalanceOverflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Account balance would exceed BIGINT range",
        ) from exc
    return AccountBalance.model_validate(account)


@router.get("/{account_id}/balance", response_model=AccountBalance)
async def read_balance_endpoint(
    account_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> AccountBalance:
    try:
        account = await get_account(session, account_id)
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found") from exc
    return AccountBalance.model_validate(account)
