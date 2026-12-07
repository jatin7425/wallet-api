from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection import get_session
from app.schemas.transfer import TransferRequest, TransferResponse
from app.services.transfer import (
    DestinationBalanceOverflowError,
    IdempotencyConflictError,
    InsufficientFundsError,
    SameAccountTransferError,
    TransferAccountNotFoundError,
    transfer_idempotently,
)

router = APIRouter(tags=["transfers"])


@router.post("/transfers", response_model=TransferResponse, status_code=status.HTTP_201_CREATED)
async def transfer_endpoint(
    request: TransferRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_session),
) -> TransferResponse:
    if idempotency_key is None or not idempotency_key.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required and cannot be empty",
        )

    try:
        record = await transfer_idempotently(
            session,
            idempotency_key.strip(),
            request.from_account_id,
            request.to_account_id,
            request.amount,
        )
    except TransferAccountNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found") from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (SameAccountTransferError, InsufficientFundsError, DestinationBalanceOverflowError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return TransferResponse(
        transaction_id=record.id,
        from_account_id=record.from_account_id,
        to_account_id=record.to_account_id,
        amount=record.amount,
        status="completed",
    )
