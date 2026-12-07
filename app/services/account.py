from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account import Account

MAX_BALANCE = 2**63 - 1


class AccountNotFoundError(Exception):
    pass


class AccountBalanceOverflowError(Exception):
    pass


async def create_account(session: AsyncSession) -> Account:
    account = Account()
    session.add(account)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return account


async def deposit(session: AsyncSession, account_id: UUID, amount: int) -> Account:
    async with session.begin():
        result = await session.execute(
            update(Account)
            .where(Account.id == account_id, Account.balance <= MAX_BALANCE - amount)
            .values(balance=Account.balance + amount)
            .returning(Account.id)
        )
        updated_account_id = result.scalar_one_or_none()
        if updated_account_id is None:
            account_exists = await session.scalar(select(Account.id).where(Account.id == account_id))
            if account_exists is None:
                raise AccountNotFoundError
            raise AccountBalanceOverflowError

        account = await session.scalar(select(Account).where(Account.id == account_id))
        assert account is not None
    return account


async def get_account(session: AsyncSession, account_id: UUID) -> Account:
    account = await session.scalar(select(Account).where(Account.id == account_id))
    if account is None:
        raise AccountNotFoundError
    return account
