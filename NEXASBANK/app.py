import ledger

from fastapi import FastAPI
import sqlite3
from pathlib import Path
app = FastAPI(title="NEXASBANK", version="1.0.0")
@app.get("/health")
def health_check():
    return {"status": "useful" , "message": "NEXASBANK is cleared" , "service": "NEXASBANK"}

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException, Response
from pydantic import BaseModel, Field, StrictInt

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("nexasbank")

DB_PATH = Path(
    os.environ.get(
        "NEXASBANK_DB_PATH",
        str(Path(__file__).resolve().parent / "nexasbank.sqlite3"),
    )
)
MAX_TRANSFER_KOBO = int(os.environ.get("NEXASBANK_MAX_TRANSFER_KOBO", "100000000"))
MAX_TRANSFERS_PER_MINUTE = 5
RECONCILE_AFTER_SECONDS = 60


class AccountCreate(BaseModel):
    account_id: str = Field(min_length=1, max_length=64)
    opening_balance_kobo: StrictInt = Field(ge=0, le=9_223_372_036_854_775_807)


class TransferRequest(BaseModel):
    source_account_id: str = Field(min_length=1, max_length=64)
    destination_account_id: str = Field(min_length=1, max_length=64)
    amount_kobo: StrictInt = Field(gt=0, le=9_223_372_036_854_775_807)
    idempotency_key: str = Field(min_length=16, max_length=128)


class AccountReceipt(BaseModel):
    account_id: str
    balance_kobo: int
    currency: str = "NGN"


class TransferReceipt(BaseModel):
    transfer_id: str
    source_account_id: str
    destination_account_id: str
    amount_kobo: int
    currency: str
    status: str
    rail: str
    rail_reference: str | None
    failure_reason: str | None
    created_at: str


@contextmanager
def database() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(DB_PATH), timeout=30, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    try:
        yield connection
    finally:
        connection.close()


@contextmanager
def immediate_transaction(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        connection.rollback()
        raise
    else:
        connection.commit()


def initialize_database() -> None:
    with database() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                account_id TEXT PRIMARY KEY,
                balance_kobo INTEGER NOT NULL
                    CHECK (typeof(balance_kobo) = 'integer' AND balance_kobo >= 0),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS transfers (
                transfer_id TEXT PRIMARY KEY,
                source_account_id TEXT NOT NULL REFERENCES accounts(account_id),
                destination_account_id TEXT NOT NULL,
                amount_kobo INTEGER NOT NULL
                    CHECK (typeof(amount_kobo) = 'integer' AND amount_kobo > 0),
                currency TEXT NOT NULL CHECK (currency = 'NGN'),
                status TEXT NOT NULL
                    CHECK (status IN ('PENDING', 'UNKNOWN', 'CONFIRMED', 'FAILED')),
                rail TEXT NOT NULL
                    CHECK (rail IN ('NIBSS_PRIMARY', 'UPSL_FAILOVER')),
                rail_reference TEXT,
                failure_reason TEXT,
                created_at TEXT NOT NULL,
                created_at_epoch REAL NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS idempotency_records (
                source_account_id TEXT NOT NULL REFERENCES accounts(account_id),
                idempotency_key TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                transfer_id TEXT NOT NULL UNIQUE REFERENCES transfers(transfer_id),
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (source_account_id, idempotency_key)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS ledger_entries (
                entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                transfer_id TEXT REFERENCES transfers(transfer_id),
                account_ref TEXT NOT NULL,
                amount_kobo INTEGER NOT NULL
                    CHECK (typeof(amount_kobo) = 'integer' AND amount_kobo != 0),
                entry_type TEXT NOT NULL
                    CHECK (entry_type IN ('OPENING', 'TRANSFER', 'REFUND')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS transfer_attempts (
                attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_account_id TEXT NOT NULL REFERENCES accounts(account_id),
                created_at_epoch REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_transfer_reconciliation
                ON transfers(status, created_at_epoch);
            CREATE INDEX IF NOT EXISTS ix_transfer_velocity
                ON transfer_attempts(source_account_id, created_at_epoch);
            """
        )


def now_utc() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def transfer_receipt(row: sqlite3.Row) -> dict:
    return {
        "transfer_id": row["transfer_id"],
        "source_account_id": row["source_account_id"],
        "destination_account_id": row["destination_account_id"],
        "amount_kobo": row["amount_kobo"],
        "currency": row["currency"],
        "status": row["status"],
        "rail": row["rail"],
        "rail_reference": row["rail_reference"],
        "failure_reason": row["failure_reason"],
        "created_at": row["created_at"],
    }


def save_receipt(connection: sqlite3.Connection, transfer_id: str) -> dict:
    row = connection.execute(
        "SELECT * FROM transfers WHERE transfer_id = ?", (transfer_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Transfer not found")
    receipt = transfer_receipt(row)
    connection.execute(
        "UPDATE idempotency_records SET response_json = ? WHERE transfer_id = ?",
        (json.dumps(receipt, sort_keys=True), transfer_id),
    )
    return receipt


def request_fingerprint(request: TransferRequest) -> str:
    request_data = {
        "source_account_id": request.source_account_id,
        "destination_account_id": request.destination_account_id,
        "amount_kobo": request.amount_kobo,
        "currency": "NGN",
    }
    encoded = json.dumps(request_data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def switch_mode(variable: str, default: str) -> str:
    mode = os.environ.get(variable, default).upper()
    allowed = {"CONFIRMED", "FAILED", "UNKNOWN", "UNAVAILABLE", "PENDING"}
    if mode not in allowed:
        raise RuntimeError(f"{variable} must be one of {sorted(allowed)}")
    return mode


def apply_switch_result(
    transfer_id: str,
    rail: str,
    status: str,
    reference: str | None = None,
    reason: str | None = None,
) -> None:
    if status in {"UNAVAILABLE", "UNKNOWN"}:
        status = "UNKNOWN"

    with database() as connection:
        with immediate_transaction(connection):
            transfer = connection.execute(
                "SELECT * FROM transfers WHERE transfer_id = ?", (transfer_id,)
            ).fetchone()
            if transfer is None:
                raise HTTPException(status_code=404, detail="Transfer not found")
            if transfer["status"] in {"CONFIRMED", "FAILED"}:
                return

            if status == "FAILED":
                amount = transfer["amount_kobo"]
                source = transfer["source_account_id"]
                updated = connection.execute(
                    """
                    UPDATE accounts
                    SET balance_kobo = balance_kobo + ?
                    WHERE account_id = ?
                    """,
                    (amount, source),
                )
                if updated.rowcount != 1:
                    raise HTTPException(status_code=500, detail="Refund could not be posted")
                connection.executemany(
                    """
                    INSERT INTO ledger_entries
                        (transfer_id, account_ref, amount_kobo, entry_type, created_at)
                    VALUES (?, ?, ?, 'REFUND', ?)
                    """,
                    [
                        (transfer_id, f"account:{source}", amount, now_utc()),
                        (transfer_id, "clearing:outbound", -amount, now_utc()),
                    ],
                )

            connection.execute(
                """
                UPDATE transfers
                SET status = ?, rail = ?, rail_reference = ?, failure_reason = ?,
                    updated_at = ?
                WHERE transfer_id = ?
                """,
                (status, rail, reference, reason, now_utc(), transfer_id),
            )
            save_receipt(connection, transfer_id)


def send_to_simulated_rail(transfer_id: str, rail: str) -> str:
    if rail == "NIBSS_PRIMARY":
        return switch_mode("NEXASBANK_PRIMARY_MODE", "CONFIRMED")
    return switch_mode("NEXASBANK_BACKUP_MODE", "CONFIRMED")


def submit_transfer(transfer_id: str) -> None:
    rail = "NIBSS_PRIMARY"
    status = send_to_simulated_rail(transfer_id, rail)

    if status == "UNAVAILABLE":
        rail = "UPSL_FAILOVER"
        with database() as connection:
            with immediate_transaction(connection):
                connection.execute(
                    "UPDATE transfers SET rail = ?, updated_at = ? WHERE transfer_id = ?",
                    (rail, now_utc(), transfer_id),
                )
                save_receipt(connection, transfer_id)
        status = send_to_simulated_rail(transfer_id, rail)
        if status == "UNAVAILABLE":
            status = "FAILED"
            reason = "Both simulated rails were unavailable before acceptance"
        else:
            reason = "Simulated failover result"
    else:
        reason = "Simulated primary result"

    reference = (
        None
        if reason == "Both simulated rails were unavailable before acceptance"
        else f"{rail}-{transfer_id}"
    )
    apply_switch_result(transfer_id, rail, status, reference, reason)


def create_account_record(request: AccountCreate) -> dict:
    created_at = now_utc()
    try:
        with database() as connection:
            with immediate_transaction(connection):
                connection.execute(
                    """
                    INSERT INTO accounts(account_id, balance_kobo, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (request.account_id, request.opening_balance_kobo, created_at),
                )
                if request.opening_balance_kobo:
                    connection.executemany(
                        """
                        INSERT INTO ledger_entries
                            (transfer_id, account_ref, amount_kobo, entry_type, created_at)
                        VALUES (NULL, ?, ?, 'OPENING', ?)
                        """,
                        [
                            (
                                f"account:{request.account_id}",
                                request.opening_balance_kobo,
                                created_at,
                            ),
                            (
                                "system:opening-capital",
                                -request.opening_balance_kobo,
                                created_at,
                            ),
                        ],
                    )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Account already exists") from exc
    return {
        "account_id": request.account_id,
        "balance_kobo": request.opening_balance_kobo,
        "currency": "NGN",
    }


def process_transfer(request: TransferRequest) -> tuple[dict, bool]:
    if request.source_account_id == request.destination_account_id:
        raise HTTPException(
            status_code=422,
            detail="Source and destination accounts must differ",
        )
    if request.amount_kobo > MAX_TRANSFER_KOBO:
        raise HTTPException(status_code=422, detail="Transfer exceeds the configured cap")

    fingerprint = request_fingerprint(request)
    transfer_id = str(uuid.uuid4())
    created_at = now_utc()
    created_at_epoch = time.time()

    with database() as connection:
        with immediate_transaction(connection):
            previous = connection.execute(
                """
                SELECT request_hash, response_json
                FROM idempotency_records
                WHERE source_account_id = ? AND idempotency_key = ?
                """,
                (request.source_account_id, request.idempotency_key),
            ).fetchone()
            if previous is not None:
                if previous["request_hash"] != fingerprint:
                    raise HTTPException(
                        status_code=409,
                        detail="Idempotency key was already used for a different request",
                    )
                return json.loads(previous["response_json"]), True

            account = connection.execute(
                "SELECT balance_kobo FROM accounts WHERE account_id = ?",
                (request.source_account_id,),
            ).fetchone()
            if account is None:
                raise HTTPException(status_code=404, detail="Source account not found")

            try:
                ledger.validate_transfer(request.amount_kobo, account["balance_kobo"])
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            attempts = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM transfer_attempts
                WHERE source_account_id = ? AND created_at_epoch >= ?
                """,
                (
                    request.source_account_id,
                    created_at_epoch - 60,
                ),
            ).fetchone()["count"]
            if attempts >= MAX_TRANSFERS_PER_MINUTE:
                raise HTTPException(status_code=429, detail="Transfer velocity limit exceeded")

            connection.execute(
                """
                INSERT INTO transfer_attempts(source_account_id, created_at_epoch)
                VALUES (?, ?)
                """,
                (request.source_account_id, created_at_epoch),
            )
            connection.execute(
                """
                INSERT INTO transfers(
                    transfer_id, source_account_id, destination_account_id,
                    amount_kobo, currency, status, rail, created_at,
                    created_at_epoch, updated_at
                ) VALUES (?, ?, ?, ?, 'NGN', 'PENDING', 'NIBSS_PRIMARY', ?, ?, ?)
                """,
                (
                    transfer_id,
                    request.source_account_id,
                    request.destination_account_id,
                    request.amount_kobo,
                    created_at,
                    created_at_epoch,
                    created_at,
                ),
            )
            updated = connection.execute(
                """
                UPDATE accounts SET balance_kobo = balance_kobo - ?
                WHERE account_id = ? AND balance_kobo >= ?
                """,
                (
                    request.amount_kobo,
                    request.source_account_id,
                    request.amount_kobo,
                ),
            )
            if updated.rowcount != 1:
                raise HTTPException(status_code=422, detail="Insufficient funds")

            connection.executemany(
                """
                INSERT INTO ledger_entries
                    (transfer_id, account_ref, amount_kobo, entry_type, created_at)
                VALUES (?, ?, ?, 'TRANSFER', ?)
                """,
                [
                    (
                        transfer_id,
                        f"account:{request.source_account_id}",
                        -request.amount_kobo,
                        created_at,
                    ),
                    (
                        transfer_id,
                        "clearing:outbound",
                        request.amount_kobo,
                        created_at,
                    ),
                ],
            )
            receipt = {
                "transfer_id": transfer_id,
                "source_account_id": request.source_account_id,
                "destination_account_id": request.destination_account_id,
                "amount_kobo": request.amount_kobo,
                "currency": "NGN",
                "status": "PENDING",
                "rail": "NIBSS_PRIMARY",
                "rail_reference": None,
                "failure_reason": None,
                "created_at": created_at,
            }
            connection.execute(
                """
                INSERT INTO idempotency_records(
                    source_account_id, idempotency_key, request_hash,
                    transfer_id, response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    request.source_account_id,
                    request.idempotency_key,
                    fingerprint,
                    transfer_id,
                    json.dumps(receipt, sort_keys=True),
                    created_at,
                ),
            )

    submit_transfer(transfer_id)
    return get_transfer_record(transfer_id), False


def get_transfer_record(transfer_id: str) -> dict:
    with database() as connection:
        row = connection.execute(
            "SELECT * FROM transfers WHERE transfer_id = ?", (transfer_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Transfer not found")
    return transfer_receipt(row)


def reconcile_pending_transfers() -> int:
    cutoff = time.time() - RECONCILE_AFTER_SECONDS
    with database() as connection:
        transfers = connection.execute(
            """
            SELECT transfer_id, rail
            FROM transfers
            WHERE status IN ('PENDING', 'UNKNOWN') AND created_at_epoch <= ?
            ORDER BY created_at_epoch
            """,
            (cutoff,),
        ).fetchall()

    count = 0
    for transfer in transfers:
        variable = (
            "NEXASBANK_PRIMARY_RECONCILE_MODE"
            if transfer["rail"] == "NIBSS_PRIMARY"
            else "NEXASBANK_BACKUP_RECONCILE_MODE"
        )
        status = switch_mode(variable, "UNKNOWN")
        if status in {"CONFIRMED", "FAILED"}:
            reference = f"{transfer['rail']}-{transfer['transfer_id']}"
            apply_switch_result(
                transfer["transfer_id"],
                transfer["rail"],
                status,
                reference,
                "Resolved by simulated reconciliation",
            )
            count += 1
    return count


async def reconciliation_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(reconcile_pending_transfers)
        except sqlite3.Error:
            logger.exception("Reconciliation database operation failed")
        await asyncio.sleep(60)


@app.on_event("startup")
async def start_reconciliation() -> None:
    initialize_database()
    app.state.reconciliation_task = asyncio.create_task(reconciliation_loop())


@app.on_event("shutdown")
async def stop_reconciliation() -> None:
    task = getattr(app.state, "reconciliation_task", None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@app.post("/accounts", response_model=AccountReceipt, status_code=201)
def create_account(request: AccountCreate) -> AccountReceipt:
    return AccountReceipt(**create_account_record(request))


@app.get("/accounts/{account_id}", response_model=AccountReceipt)
def read_account(account_id: str) -> AccountReceipt:
    with database() as connection:
        account = connection.execute(
            "SELECT account_id, balance_kobo FROM accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return AccountReceipt(
        account_id=account["account_id"],
        balance_kobo=account["balance_kobo"],
    )


@app.post("/transfers", response_model=TransferReceipt)
def create_transfer(request: TransferRequest, response: Response) -> TransferReceipt:
    receipt, replayed = process_transfer(request)
    if receipt["status"] in {"PENDING", "UNKNOWN"}:
        response.status_code = 202
    elif replayed:
        response.status_code = 200
    else:
        response.status_code = 201
    return TransferReceipt(**receipt)


@app.get("/transfers/{transfer_id}", response_model=TransferReceipt)
def read_transfer(transfer_id: str) -> TransferReceipt:
    return TransferReceipt(**get_transfer_record(transfer_id))
