import hashlib
import json
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account import Account, IdempotencyKey, Transaction

MAX_BALANCE = 2**63 - 1


class TransferError(Exception):
    pass


class TransferAccountNotFoundError(TransferError):
    pass


class SameAccountTransferError(TransferError):
    pass


class InsufficientFundsError(TransferError):
    pass


class DestinationBalanceOverflowError(TransferError):
    pass


class IdempotencyConflictError(TransferError):
    pass


def normalized_request_hash(from_account_id: UUID, to_account_id: UUID, amount: int) -> str:
    normalized_payload = json.dumps(
        {
            "amount": amount,
            "from_account_id": str(from_account_id),
            "to_account_id": str(to_account_id),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(normalized_payload.encode("utf-8")).hexdigest()


async def _execute_transfer(
    session: AsyncSession,
    from_account_id: UUID,
    to_account_id: UUID,
    amount: int,
) -> Transaction:
    if from_account_id == to_account_id:
        raise SameAccountTransferError("Source and destination accounts must differ")

    accounts = await session.scalars(select(Account).where(Account.id.in_((from_account_id, to_account_id))))
    existing_accounts = {account.id for account in accounts}
    if from_account_id not in existing_accounts or to_account_id not in existing_accounts:
        raise TransferAccountNotFoundError("Account not found")

    debit = await session.execute(
        update(Account)
        .where(Account.id == from_account_id, Account.balance >= amount)
        .values(balance=Account.balance - amount)
        .returning(Account.id)
    )
    if debit.scalar_one_or_none() is None:
        raise InsufficientFundsError("Insufficient balance")

    credit = await session.execute(
        update(Account)
        .where(Account.id == to_account_id, Account.balance <= MAX_BALANCE - amount)
        .values(balance=Account.balance + amount)
        .returning(Account.id)
    )
    if credit.scalar_one_or_none() is None:
        raise DestinationBalanceOverflowError("Destination balance would exceed BIGINT range")

    record = Transaction(
        from_account_id=from_account_id,
        to_account_id=to_account_id,
        amount=amount,
        status="completed",
    )
    session.add(record)
    await session.flush()
    return record


async def transfer(
    session: AsyncSession,
    from_account_id: UUID,
    to_account_id: UUID,
    amount: int,
) -> Transaction:
    async with session.begin():
        await session.execute(text("BEGIN IMMEDIATE"))
        record = await _execute_transfer(session, from_account_id, to_account_id, amount)
    return record


async def transfer_idempotently(
    session: AsyncSession,
    key: str,
    from_account_id: UUID,
    to_account_id: UUID,
    amount: int,
) -> Transaction:
    request_hash = normalized_request_hash(from_account_id, to_account_id, amount)
    try:
        async with session.begin():
            await session.execute(text("BEGIN IMMEDIATE"))
            existing = await session.scalar(select(IdempotencyKey).where(IdempotencyKey.key == key))
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise IdempotencyConflictError("Idempotency key was already used for a different request")
                if existing.transaction_id is None:
                    raise IdempotencyConflictError("Transfer for this idempotency key is not complete")
                transaction = await session.get(Transaction, existing.transaction_id)
                if transaction is None:
                    raise IdempotencyConflictError("Stored transfer result is unavailable")
                return transaction

            reservation = IdempotencyKey(key=key, request_hash=request_hash)
            session.add(reservation)
            await session.flush()

            transaction = await _execute_transfer(session, from_account_id, to_account_id, amount)
            reservation.transaction_id = transaction.id
            await session.flush()
        return transaction
    except IntegrityError:
        existing = await session.scalar(select(IdempotencyKey).where(IdempotencyKey.key == key))
        if existing is None:
            raise
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError("Idempotency key was already used for a different request")
        if existing.transaction_id is None:
            raise IdempotencyConflictError("Transfer for this idempotency key is not complete")
        transaction = await session.get(Transaction, existing.transaction_id)
        if transaction is None:
            raise IdempotencyConflictError("Stored transfer result is unavailable")
        return transaction
