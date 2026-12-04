from contextlib import asynccontextmanager
from uuid import UUID

import psycopg

from fastapi import FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt

from . import audit as audit_module
from . import db, idempotency, ledger
from .errors import LedgerError, Retryable


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.migrate()
    db.pool()
    yield
    db.close_pool()


app = FastAPI(title="Khata", description="A double-entry payments ledger. Amounts are integer paise.", lifespan=lifespan)


@app.exception_handler(LedgerError)
def ledger_error(_, exc: LedgerError):
    return JSONResponse(exc.body(), status_code=exc.status)


@app.exception_handler(Retryable)
def retryable(_, exc: Retryable):
    return JSONResponse({"error": {"code": "try_again", "message": "Busy. Retry with the same Idempotency-Key."}},
                        status_code=503, headers={"Retry-After": "1"})


@app.exception_handler(psycopg.OperationalError)
def database_unavailable(_, exc: psycopg.OperationalError):
    # The database connection dropped mid-request. Whatever was in flight was rolled back by Postgres.
    return JSONResponse({"error": {"code": "try_again", "message": "Database unavailable. Retry with the same Idempotency-Key."}},
                        status_code=503, headers={"Retry-After": "1"})


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class MoneyIn(BaseModel):
    account_id: int
    amount: StrictInt = Field(gt=0, description="paise")
    note: str | None = Field(default=None, max_length=200)


class TransferIn(BaseModel):
    source: int
    destination: int
    amount: StrictInt = Field(gt=0, description="paise")
    note: str | None = Field(default=None, max_length=200)


class RefundIn(BaseModel):
    amount: StrictInt | None = Field(default=None, gt=0, description="paise; omit to refund everything left")
    note: str | None = Field(default=None, max_length=200)


def _money_request(response: Response, key: str | None, method: str, path: str, body: BaseModel, operation):
    """Shared path for every request that moves money: require a key, run at most once."""
    if not key:
        raise HTTPException(400, "Idempotency-Key header is required for requests that move money")
    if len(key) > 255:
        raise HTTPException(400, "Idempotency-Key must be at most 255 characters")
    request_fingerprint = idempotency.fingerprint(method, path, body.model_dump(mode="json"))
    status, payload, replayed = idempotency.run(db.pool(), key, request_fingerprint, operation)
    headers = {"Idempotent-Replayed": "true"} if replayed else {}
    return JSONResponse(payload, status_code=status, headers=headers)


@app.get("/healthz")
def healthz():
    with db.pool().connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.post("/accounts", status_code=201)
def create_account(body: AccountIn):
    with db.pool().connection() as conn:
        return ledger.create_account(conn, body.name)


@app.get("/accounts/{account_id}")
def get_account(account_id: int):
    with db.pool().connection() as conn:
        return ledger.get_account(conn, account_id)


@app.get("/accounts/{account_id}/entries")
def get_statement(account_id: int, after: int = 0, limit: int = Query(default=50, ge=1, le=200)):
    with db.pool().connection() as conn:
        return ledger.statement(conn, account_id, after, limit)


@app.post("/deposits", status_code=201)
def deposit(body: MoneyIn, response: Response, idempotency_key: str | None = Header(default=None)):
    return _money_request(response, idempotency_key, "POST", "/deposits", body,
                          lambda conn: ledger.deposit(conn, body.account_id, body.amount, body.note))


@app.post("/withdrawals", status_code=201)
def withdraw(body: MoneyIn, response: Response, idempotency_key: str | None = Header(default=None)):
    return _money_request(response, idempotency_key, "POST", "/withdrawals", body,
                          lambda conn: ledger.withdraw(conn, body.account_id, body.amount, body.note))


@app.post("/transfers", status_code=201)
def transfer(body: TransferIn, response: Response, idempotency_key: str | None = Header(default=None)):
    return _money_request(response, idempotency_key, "POST", "/transfers", body,
                          lambda conn: ledger.transfer(conn, body.source, body.destination, body.amount, body.note))


@app.post("/transfers/{txn_id}/refunds", status_code=201)
def refund(txn_id: UUID, body: RefundIn, response: Response, idempotency_key: str | None = Header(default=None)):
    return _money_request(response, idempotency_key, "POST", f"/transfers/{txn_id}/refunds", body,
                          lambda conn: ledger.refund(conn, txn_id, body.amount, body.note))


@app.get("/transactions/{txn_id}")
def get_transaction(txn_id: UUID):
    with db.pool().connection() as conn:
        return ledger.get_transaction(conn, txn_id)


@app.get("/audit")
def audit():
    """Reconcile the whole ledger. HTTP 200 if the books are consistent, 500 if any check fails."""
    report = audit_module.audit(db.pool())
    return JSONResponse(report, status_code=200 if report["ok"] else 500)
