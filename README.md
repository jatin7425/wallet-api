# Wallet API

## Quick start

From the `wallet-api/` directory, this single command creates a virtual environment, installs dependencies, and starts the API:

```sh
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt && .venv/bin/uvicorn app.main:app --reload
```

The API is available at `http://127.0.0.1:8000`. Interactive documentation is at `/docs`; `GET /health` does not require an idempotency key.

## Overview

A small asynchronous wallet API for creating accounts, depositing paise, reading balances, and transferring money. Amounts are represented as integer paise; the API does not use floating-point money values.

## Technology stack

- Python 3.12+
- FastAPI and Uvicorn
- SQLAlchemy 2 async ORM with aiosqlite
- SQLite
- Pydantic v2 and Pydantic Settings
- Pytest and HTTPX / FastAPI TestClient

## Features

- UUID account and transaction identifiers.
- Non-negative account balances stored as `BIGINT`.
- Positive, strict integer validation for deposits and transfers, bounded to the signed `BIGINT` range.
- Atomic transfer debit, credit, transaction history, and idempotency record.
- Database uniqueness for idempotency keys.
- SQLite foreign key enforcement for transaction account references and idempotency transaction references.
- Temporary isolated SQLite databases in tests.

## Project structure

```text
app/
├── core/
│   └── config.py                Application settings
├── database/
│   └── connection.py            Async engine, session dependency, SQLite pragmas
├── models/
│   ├── account.py               Account, Transaction, IdempotencyKey models
│   └── __init__.py
├── schemas/
│   ├── account.py               Account request and response models
│   └── transfer.py              Transfer request and response models
├── routers/
│   ├── accounts.py              Account endpoints
│   └── transfers.py             Transfer endpoint
├── services/
│   ├── account.py               Account operations
│   └── transfer.py              Transfer and idempotency operations
└── main.py                      FastAPI application and database initialization
tests/
└── test_accounts.py             Account, transfer, concurrency, and invariant tests
requirements.txt
.env.example
```

## Environment configuration

Settings can be supplied as environment variables or in a local `.env` file. To start from the sample:

```sh
cp .env.example .env
```

Available settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_NAME` | `Wallet API` | FastAPI title |
| `DATABASE_URL` | `sqlite+aiosqlite:///./wallet.db` | Async SQLAlchemy database URL |

The default database file is relative to the working directory from which Uvicorn is started.

## Database initialization

At application startup, SQLAlchemy creates the account, transaction, and idempotency tables if they do not exist. SQLite foreign key enforcement is enabled on each application database connection. This uses `metadata.create_all`; it does not alter existing schemas or replace a migration system.

## API endpoints

### Create account

`POST /accounts` returns `201 Created` with a zero balance and creation timestamp.

### Deposit

`POST /accounts/{account_id}/deposit` accepts an integer paise amount, for example:

```json
{"amount": 10000}
```

### Read balance

`GET /accounts/{account_id}/balance` returns the account UUID and its current integer balance.

### Transfer

`POST /transfers` requires an `Idempotency-Key` header and integer-paise amount. The brief describes idempotency as optional; this implementation makes the key required on purpose so clients can safely retry transfer requests. Successful transfers update both balances atomically and return a transaction receipt.

## Transaction safety

Transfer service operations reserve SQLite's write lock before checking balances, then verify both accounts and execute conditional debit and credit updates. The history row and idempotency row are written in the same SQLAlchemy transaction. A failure rolls all of these writes back. A conditional debit prevents spending more than the current balance, and a conditional credit prevents exceeding signed `BIGINT` capacity. Deposits also use a conditional update to prevent overflow.

SQLite serializes writers. Concurrent transfer requests therefore wait for the current writer and then validate against committed balances. The application configures a 30-second SQLite busy timeout; database lock failures after that timeout surface as server errors rather than being silently retried.

## Idempotency

Clients send a non-empty `Idempotency-Key` with each transfer. The service canonicalizes the UUIDs and amount, hashes that normalized payload with SHA-256, and stores the hash with the unique key and resulting transaction ID. Repeating the key and payload returns the original completed transfer. Reusing a key with a different payload returns `409 Conflict`.

The key reservation, transfer, and transaction link commit together. If validation or a database operation fails, the transaction rolls back the reservation, so a corrected request can retry with the same key. SQLite's write lock serializes simultaneous requests; a database unique constraint is an additional guard against duplicate keys.

## Tests

From `wallet-api/`, run:

```sh
pytest
```

Tests cover account and deposit behavior, financial invariants, successful and failed transfers, idempotency replays and conflicts, concurrent overspending, concurrent duplicate requests, concurrent independent transfers, and SQLite foreign key enforcement. Each test uses a temporary database and does not modify the development database.

## Known limitations

- SQLite allows one writer at a time; high write concurrency may increase latency or reach the busy timeout.
- There is no automatic retry policy for database lock errors.
- Idempotency keys are retained indefinitely; there is no expiry or cleanup process.
- Startup uses `create_all`, not schema migrations.
- SQLite does not preserve timezone metadata in stored timestamps, though application timestamp defaults are UTC-aware.

Given more time, I would replace SQLite's single-writer setup with a database suited to higher write concurrency, while keeping the conditional balance updates and transaction guarantees.

## Submission notes

I used Codex to build and review the implementation, and ran the full test suite: 33 tests passed. The core wallet flows and optional idempotency, concurrency, and persistent storage are complete; I skipped a live deployment. Publishing this repository to GitHub is still pending.
