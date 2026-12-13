# NEXASBANK

A small FastAPI banking-ledger demo backed by SQLite and a C++ transfer-validation extension. Transfer rails are simulated; this project is not connected to a real bank or payment network.

**Development status: In development.** Features, interfaces, and operating assumptions may change as the prototype evolves.

## The idea

NEXASBANK explores a transaction-switch layer that could help traditional banks, commercial banks, and fintechs connect to payment services through a consistent interface. The aim is to make transfer processing easier to integrate, track, and recover when a payment outcome is delayed or a route is unavailable.

The prototype is a starting point for that idea, not a deployed Nigerian banking switch. Its bank/rail names are simulation labels, and it has no live NIBSS, UPSL, bank, or fintech connections. It does not perform settlement between institutions or credit a real destination account.

## Problems the idea targets and prototype responses

| Problem to solve | What the prototype does | Current limitation |
| --- | --- | --- |
| Each institution or provider may expose a different integration workflow. | Provides a small, consistent HTTP API for account records and transfer requests. | There are no institution-specific connector adapters or live partner integrations yet. |
| A route can be unavailable, or a request can have an uncertain outcome. | Simulates a primary route and backup failover, records transfer states, and periodically reconciles older `PENDING` or `UNKNOWN` transfers. | Route responses and reconciliation are simulated with environment variables, not queried from a payment network. |
| Retrying after a timeout can submit the same transfer more than once. | Uses an idempotency key and request fingerprint: a matching retry reuses its receipt, while reusing the key for different request details returns a conflict. | This is prototype behavior backed by one SQLite database, not a distributed idempotency service. |
| Invalid amounts or insufficient balances can cause incorrect debits. | Validates positive integer kobo amounts, checks the source balance, applies a configurable transfer cap, and updates account and ledger records in a database transaction. | The prototype has no external account-balance verification or full core-banking ledger integration. |
| Repeated transfer attempts need basic guardrails. | Limits a source account to five transfer attempts per minute. | This is a simple prototype limit, not fraud detection, sanctions screening, or a configurable risk engine. |
| Operators need to identify and inspect transfer outcomes. | Assigns transfer IDs, stores status, route, references, failure details, timestamps, and ledger entries; exposes a transfer lookup endpoint. | There is no operator dashboard, alerting, or production audit pipeline. |

These are design goals and prototype responses, not claims that the project has measured or solved every payment challenge in Nigeria. Production use would require institution-approved integrations, security controls, operational processes, and regulatory and compliance review.

## What each technology does

- **Python is the application brain.** `app.py` defines the FastAPI endpoints and request/response models, coordinates transfer processing, manages idempotency and route decisions, persists data through SQLite, and runs the reconciliation loop.
- **C++ is a focused native helper.** `ledger.cpp` builds the `ledger` Python extension; its `validate_transfer` function checks that an amount is positive and does not exceed the supplied source balance. It does not route, settle, or manage the overall ledger.
- **SQLite stores prototype state.** It holds accounts, transfers, idempotency records, transfer attempts, and ledger entries. A production switch would need storage and recovery architecture suited to its availability, scale, and institution requirements.
- **Docker packages the service.** The Dockerfile builds the C++ extension and runs the Python API; Compose supplies a persistent database volume for local evaluation.

## Requirements

- Python 3.12 (or another compatible Python version)
- A C++ compiler to build the `ledger` extension
- Docker and Docker Compose for the containerized setup

On Windows, use the Python launcher (`py`) if the `python` command is unavailable. The checked-in `.pyd` file is built for CPython 3.15, so it cannot be imported by Python 3.12; install the project to build an extension for the selected interpreter.

## Run locally

From the project directory, create and activate a virtual environment, then install the dependencies and extension:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install .
```

Start the API:

```powershell
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

The API is available at <http://127.0.0.1:8000>. Interactive API documentation is at <http://127.0.0.1:8000/docs>. By default, SQLite data is stored in `nexasbank.sqlite3` in the project directory.

## Run with Docker Compose

From the project directory:

```powershell
docker compose up --build
```

Compose publishes the API on port 8000 and stores its database in the persistent `nexasbank-data` volume. Stop the service with `Ctrl+C`; run `docker compose down` to stop and remove the container.

## API overview

- `GET /health` — service health response
- `POST /accounts` — create an account
- `GET /accounts/{account_id}` — retrieve an account and balance
- `POST /transfers` — submit a transfer
- `GET /transfers/{transfer_id}` — retrieve a transfer

Amounts are integer **kobo** (100 kobo = 1 NGN). For example, create an account with an opening balance of NGN 10:

```json
{
  "account_id": "account-001",
  "opening_balance_kobo": 1000
}
```

Submit it as JSON to `POST /accounts`. A transfer request to `POST /transfers` looks like:

```json
{
  "source_account_id": "account-001",
  "destination_account_id": "account-002",
  "amount_kobo": 250,
  "idempotency_key": "transfer-demo-000001"
}
```

The idempotency key must be 16–128 characters. Transfer statuses include `PENDING`, `UNKNOWN`, `CONFIRMED`, and `FAILED`. The simulated primary and backup rail outcomes can be configured with `NEXASBANK_PRIMARY_MODE` and `NEXASBANK_BACKUP_MODE` (`CONFIRMED`, `FAILED`, `UNKNOWN`, `UNAVAILABLE`, or `PENDING`).

## Configuration

- `NEXASBANK_DB_PATH` — SQLite file path (defaults to `nexasbank.sqlite3` beside `app.py`)
- `NEXASBANK_MAX_TRANSFER_KOBO` — maximum permitted transfer amount in kobo (defaults to `100000000`)
- `NEXASBANK_PRIMARY_MODE` — simulated primary rail outcome (defaults to `CONFIRMED`)
- `NEXASBANK_BACKUP_MODE` — simulated backup rail outcome (defaults to `CONFIRMED`)

## Tests

Run the integration tests from the project directory:

```powershell
py -3.12 -m unittest discover -s tests
```

## Disclaimer

NEXASBANK is experimental software for demonstration and development only. It is not a licensed bank, financial service, payment processor, or production-ready banking switch, and it is not financial or legal advice. It is not connected to Nigerian payment rails or real financial institutions. Do not use it to process real money or store real customer, account, or payment credentials. No warranty is provided; any future real-world deployment would require appropriate authorization, security review, compliance work, and operational controls.

