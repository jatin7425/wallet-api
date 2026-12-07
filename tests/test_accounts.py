import asyncio
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.connection import configure_sqlite_foreign_keys, get_session
from app.main import create_app
from app.models.account import Account, Base, IdempotencyKey, Transaction
from app.services.transfer import InsufficientFundsError, transfer


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    database_path = tmp_path / "test_wallet.db"
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    configure_sqlite_foreign_keys(test_engine)
    application = create_app(test_engine)
    application.state.database_path = database_path
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)

    async def override_get_session():
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_session] = override_get_session
    with TestClient(application) as test_client:
        yield test_client
    application.dependency_overrides.clear()


def create_account(client: TestClient, balance: int = 0) -> str:
    response = client.post("/accounts")
    assert response.status_code == 201
    account_id = response.json()["id"]
    if balance:
        deposit_response = client.post(f"/accounts/{account_id}/deposit", json={"amount": balance})
        assert deposit_response.status_code == 200
    return account_id


def request_payload(source_id: str, destination_id: str, amount: int) -> dict[str, str | int]:
    return {"from_account_id": source_id, "to_account_id": destination_id, "amount": amount}


def transfer_request(
    client: TestClient,
    source_id: str,
    destination_id: str,
    amount: int,
    key: str = "test-transfer",
):
    return client.post(
        "/transfers",
        json=request_payload(source_id, destination_id, amount),
        headers={"Idempotency-Key": key},
    )


def balances(client: TestClient) -> list[int]:
    with sqlite3.connect(client.app.state.database_path) as database:
        return [row[0] for row in database.execute("SELECT balance FROM accounts")]


def transaction_rows(client: TestClient) -> list[tuple[str, str, str, int, str]]:
    with sqlite3.connect(client.app.state.database_path) as database:
        return database.execute(
            "SELECT id, from_account_id, to_account_id, amount, status FROM transactions"
        ).fetchall()


def idempotency_rows(client: TestClient) -> list[tuple[str, str, str | None]]:
    with sqlite3.connect(client.app.state.database_path) as database:
        return database.execute("SELECT key, request_hash, transaction_id FROM idempotency_keys").fetchall()


def test_create_account_returns_uuid_zero_balance_and_utc_timestamp(client: TestClient) -> None:
    response = client.post("/accounts")

    assert response.status_code == 201
    result = response.json()
    assert UUID(result["id"])
    assert result["balance"] == 0
    assert datetime.fromisoformat(result["created_at"]).tzinfo == timezone.utc


def test_deposit_and_balance_read(client: TestClient) -> None:
    account_id = create_account(client)

    deposit_response = client.post(f"/accounts/{account_id}/deposit", json={"amount": 10000})
    balance_response = client.get(f"/accounts/{account_id}/balance")

    assert deposit_response.status_code == 200
    assert deposit_response.json() == {"id": account_id, "balance": 10000}
    assert balance_response.json() == {"id": account_id, "balance": 10000}


def test_deposit_adds_exactly_its_amount_to_total(client: TestClient) -> None:
    create_account(client, 1250)
    account_id = create_account(client)
    total_before = sum(balances(client))

    response = client.post(f"/accounts/{account_id}/deposit", json={"amount": 375})

    assert response.status_code == 200
    assert sum(balances(client)) == total_before + 375
    assert all(balance >= 0 for balance in balances(client))


@pytest.mark.parametrize("amount", [0, -1, 1.5, True, 2**63])
def test_deposit_rejects_invalid_amounts(client: TestClient, amount: object) -> None:
    account_id = create_account(client)

    response = client.post(f"/accounts/{account_id}/deposit", json={"amount": amount})

    assert response.status_code == 422
    assert client.get(f"/accounts/{account_id}/balance").json()["balance"] == 0


def test_missing_account_and_invalid_uuid_responses(client: TestClient) -> None:
    missing_id = "00000000-0000-0000-0000-000000000001"
    assert client.post(f"/accounts/{missing_id}/deposit", json={"amount": 1}).status_code == 404
    assert client.get(f"/accounts/{missing_id}/balance").status_code == 404
    assert client.get("/accounts/not-a-uuid/balance").status_code == 422


def test_successful_transfer_preserves_total_and_writes_one_history_record(client: TestClient) -> None:
    source_id = create_account(client, 10000)
    destination_id = create_account(client, 2000)
    total_before = sum(balances(client))

    response = transfer_request(client, source_id, destination_id, 5000)

    assert response.status_code == 201
    result = response.json()
    assert UUID(result["transaction_id"])
    assert result["from_account_id"] == source_id
    assert result["to_account_id"] == destination_id
    assert result["amount"] == 5000
    assert result["status"] == "completed"
    assert client.get(f"/accounts/{source_id}/balance").json()["balance"] == 5000
    assert client.get(f"/accounts/{destination_id}/balance").json()["balance"] == 7000
    assert sum(balances(client)) == total_before
    rows = transaction_rows(client)
    assert len(rows) == 1 and rows[0][4] == "completed"


def test_failed_transfer_does_not_modify_balances_or_write_records(client: TestClient) -> None:
    source_id = create_account(client, 1000)
    destination_id = create_account(client, 2000)
    before = balances(client)

    response = transfer_request(client, source_id, destination_id, 2000)

    assert response.status_code == 400
    assert balances(client) == before
    assert all(balance >= 0 for balance in balances(client))
    assert transaction_rows(client) == []
    assert idempotency_rows(client) == []


@pytest.mark.parametrize("missing_side", ["source", "destination"])
def test_transfer_with_missing_account_returns_404(client: TestClient, missing_side: str) -> None:
    source_id = create_account(client, 1000)
    destination_id = create_account(client)
    if missing_side == "source":
        source_id = "00000000-0000-0000-0000-000000000001"
    else:
        destination_id = "00000000-0000-0000-0000-000000000002"

    response = transfer_request(client, source_id, destination_id, 100)

    assert response.status_code == 404
    assert transaction_rows(client) == []
    assert idempotency_rows(client) == []


def test_transfer_to_same_account_returns_400(client: TestClient) -> None:
    account_id = create_account(client, 1000)

    response = transfer_request(client, account_id, account_id, 100)

    assert response.status_code == 400
    assert client.get(f"/accounts/{account_id}/balance").json()["balance"] == 1000
    assert transaction_rows(client) == []
    assert idempotency_rows(client) == []


@pytest.mark.parametrize("amount", [0, -1, 1.5, True, 2**63])
def test_transfer_rejects_invalid_amounts(client: TestClient, amount: object) -> None:
    source_id = create_account(client, 1000)
    destination_id = create_account(client)
    response = client.post(
        "/transfers",
        json=request_payload(source_id, destination_id, amount),  # type: ignore[arg-type]
        headers={"Idempotency-Key": "invalid-amount"},
    )

    assert response.status_code == 422
    assert transaction_rows(client) == []
    assert idempotency_rows(client) == []


def test_transfer_rejects_invalid_uuid(client: TestClient) -> None:
    response = client.post(
        "/transfers",
        json=request_payload("invalid", "00000000-0000-0000-0000-000000000001", 1),
        headers={"Idempotency-Key": "invalid-uuid"},
    )
    assert response.status_code == 422


def test_transfer_and_deposit_reject_bigint_overflow(client: TestClient) -> None:
    source_id = create_account(client, 100)
    destination_id = create_account(client)
    with sqlite3.connect(client.app.state.database_path) as database:
        database.execute("UPDATE accounts SET balance = ? WHERE id = ?", (2**63 - 1, destination_id.replace("-", "")))

    transfer_response = transfer_request(client, source_id, destination_id, 1)
    deposit_response = client.post(f"/accounts/{destination_id}/deposit", json={"amount": 1})

    assert transfer_response.status_code == 400
    assert deposit_response.status_code == 400
    assert client.get(f"/accounts/{source_id}/balance").json()["balance"] == 100
    assert client.get(f"/accounts/{destination_id}/balance").json()["balance"] == 2**63 - 1
    assert transaction_rows(client) == []


def test_same_idempotency_key_replays_original_result_once(client: TestClient) -> None:
    source_id = create_account(client, 10000)
    destination_id = create_account(client, 2000)

    first = transfer_request(client, source_id, destination_id, 5000, "replay-key")
    replay = transfer_request(client, source_id, destination_id, 5000, "replay-key")

    assert first.status_code == replay.status_code == 201
    assert replay.json() == first.json()
    assert client.get(f"/accounts/{source_id}/balance").json()["balance"] == 5000
    assert client.get(f"/accounts/{destination_id}/balance").json()["balance"] == 7000
    assert len(transaction_rows(client)) == len(idempotency_rows(client)) == 1


@pytest.mark.parametrize("different", ["amount", "source", "destination"])
def test_idempotency_key_with_different_payload_returns_409(client: TestClient, different: str) -> None:
    source_id = create_account(client, 10000)
    destination_id = create_account(client)
    other_source_id = create_account(client, 10000)
    other_destination_id = create_account(client)
    transfer_request(client, source_id, destination_id, 500, "conflict-key")

    if different == "amount":
        response = transfer_request(client, source_id, destination_id, 600, "conflict-key")
    elif different == "source":
        response = transfer_request(client, other_source_id, destination_id, 500, "conflict-key")
    else:
        response = transfer_request(client, source_id, other_destination_id, 500, "conflict-key")

    assert response.status_code == 409
    assert len(transaction_rows(client)) == 1


@pytest.mark.parametrize("key", [None, "", "   "])
def test_missing_or_empty_idempotency_key_returns_400(client: TestClient, key: str | None) -> None:
    source_id = create_account(client, 1000)
    destination_id = create_account(client)
    headers = {} if key is None else {"Idempotency-Key": key}

    response = client.post("/transfers", json=request_payload(source_id, destination_id, 100), headers=headers)

    assert response.status_code == 400
    assert idempotency_rows(client) == []


def test_failed_transfer_does_not_reserve_key_and_can_be_retried(client: TestClient) -> None:
    source_id = create_account(client, 1000)
    destination_id = create_account(client)

    failed = transfer_request(client, source_id, destination_id, 2000, "retry-key")
    assert failed.status_code == 400
    assert idempotency_rows(client) == []
    assert client.post(f"/accounts/{source_id}/deposit", json={"amount": 2000}).status_code == 200

    retried = transfer_request(client, source_id, destination_id, 2000, "retry-key")
    assert retried.status_code == 201
    assert client.get(f"/accounts/{source_id}/balance").json()["balance"] == 1000
    assert client.get(f"/accounts/{destination_id}/balance").json()["balance"] == 2000
    assert len(transaction_rows(client)) == len(idempotency_rows(client)) == 1


def test_concurrent_idempotency_requests_return_same_transaction(client: TestClient) -> None:
    source_id = create_account(client, 1000)
    destination_id = create_account(client)
    barrier = Barrier(2)

    def send_request():
        barrier.wait()
        return transfer_request(client, source_id, destination_id, 700, "concurrent-key")

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: send_request(), range(2)))

    assert all(response.status_code == 201 for response in responses)
    assert responses[0].json() == responses[1].json()
    assert client.get(f"/accounts/{source_id}/balance").json()["balance"] == 300
    assert client.get(f"/accounts/{destination_id}/balance").json()["balance"] == 700
    assert len(transaction_rows(client)) == len(idempotency_rows(client)) == 1


def test_concurrent_spending_cannot_overspend_source(tmp_path: Path) -> None:
    async def run() -> tuple[list[str], list[int], int]:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'overspend.db'}", connect_args={"timeout": 10})
        configure_sqlite_foreign_keys(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with factory() as session:
                source = Account(balance=10000)
                destination_b, destination_c = Account(), Account()
                session.add_all([source, destination_b, destination_c])
                await session.commit()
                source_id, b_id, c_id = source.id, destination_b.id, destination_c.id

            async def attempt(destination_id: UUID) -> str:
                async with factory() as session:
                    try:
                        await transfer(session, source_id, destination_id, 8000)
                        return "completed"
                    except InsufficientFundsError:
                        return "rejected"

            results = await asyncio.gather(attempt(b_id), attempt(c_id))
            async with factory() as session:
                final_balances = list((await session.scalars(select(Account.balance))).all())
                count = len((await session.scalars(select(Transaction.id))).all())
            return results, final_balances, count
        finally:
            await engine.dispose()

    results, final_balances, transaction_count = asyncio.run(run())
    assert results.count("completed") == results.count("rejected") == 1
    assert sum(final_balances) == 10000
    assert min(final_balances) >= 0
    assert final_balances.count(8000) == 1
    assert transaction_count == 1


def test_concurrent_independent_transfers_preserve_total(tmp_path: Path) -> None:
    async def run() -> tuple[int, int, int, list[int]]:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'independent.db'}", connect_args={"timeout": 10})
        configure_sqlite_foreign_keys(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with factory() as session:
                sources = [Account(balance=value) for value in (10000, 5000, 2000)]
                destinations = [Account() for _ in range(3)]
                session.add_all([*sources, *destinations])
                await session.commit()
                transfers = [
                    (source.id, destination.id, amount)
                    for source, destination, amount in zip(sources, destinations, (1000, 2000, 500))
                ]

            async def perform_transfer(values) -> None:
                async with factory() as session:
                    await transfer(session, *values)

            await asyncio.gather(*(perform_transfer(values) for values in transfers))
            async with factory() as session:
                final_balances = list((await session.scalars(select(Account.balance))).all())
                count = len((await session.scalars(select(Transaction.id))).all())
            return 17000, sum(final_balances), count, final_balances
        finally:
            await engine.dispose()

    before, after, count, final_balances = asyncio.run(run())
    assert before == after
    assert count == 3
    assert min(final_balances) >= 0


def test_sqlite_enforces_foreign_keys_and_unique_idempotency_keys(tmp_path: Path) -> None:
    async def run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'constraints.db'}")
        configure_sqlite_foreign_keys(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with factory() as session:
                session.add(
                    Transaction(
                        from_account_id=UUID("00000000-0000-0000-0000-000000000001"),
                        to_account_id=UUID("00000000-0000-0000-0000-000000000002"),
                        amount=1,
                        status="completed",
                    )
                )
                with pytest.raises(IntegrityError):
                    await session.commit()
                await session.rollback()

                session.add_all(
                    [
                        IdempotencyKey(key="duplicate", request_hash="a" * 64),
                        IdempotencyKey(key="duplicate", request_hash="b" * 64),
                    ]
                )
                with pytest.raises(IntegrityError):
                    await session.commit()
                await session.rollback()

                session.add(
                    IdempotencyKey(
                        key="bad-transaction-link",
                        request_hash="c" * 64,
                        transaction_id=UUID("00000000-0000-0000-0000-000000000003"),
                    )
                )
                with pytest.raises(IntegrityError):
                    await session.commit()
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(run())
