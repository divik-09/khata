"""Exactly-once handling of requests that move money.

A phone on a bad network sends "pay Rs 500", gets no reply, and sends it again. Both requests
carry the same Idempotency-Key. The key row and the money movement are written in ONE database
transaction, so there are only two possible outcomes:

  - the transaction committed: the money moved once and the response is stored under the key.
    Every retry gets that stored response back and nothing moves again.
  - the transaction did not commit (crash, timeout, kill -9): neither the key nor the money
    movement exists. The retry runs as if it were the first attempt.

There is no in-between state to clean up, which is why a crash at any point is safe.
"""
import hashlib
import json
from typing import Callable

from psycopg import Connection, errors
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import config
from .errors import LedgerError, Retryable


def fingerprint(method: str, path: str, body: dict) -> str:
    raw = f"{method} {path} {json.dumps(body, sort_keys=True, separators=(',', ':'))}"
    return hashlib.sha256(raw.encode()).hexdigest()


def run(pool: ConnectionPool, key: str, request_fingerprint: str,
        operation: Callable[[Connection], dict], success_status: int = 201) -> tuple[int, dict, bool]:
    """Run `operation` at most once for this key. Returns (status, body, was_replayed)."""
    try:
        with pool.connection() as conn, conn.transaction():
            conn.execute(f"SET LOCAL lock_timeout = '{config.LOCK_TIMEOUT}'")
            # If another request with this key is in flight, this INSERT waits for it to finish.
            claimed = conn.execute(
                "INSERT INTO idempotency_keys (key, fingerprint) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING RETURNING key",
                (key, request_fingerprint)).fetchone()
            if claimed is None:
                stored = conn.execute(
                    "SELECT fingerprint, status_code, response FROM idempotency_keys WHERE key = %s", (key,)).fetchone()
                if stored["fingerprint"] != request_fingerprint:
                    raise LedgerError(422, "idempotency_key_reused",
                                      "This Idempotency-Key was already used for a different request")
                return stored["status_code"], stored["response"], True

            try:
                with conn.transaction():  # savepoint: a refusal undoes the attempt but keeps the key row
                    status, body = success_status, operation(conn)
            except LedgerError as refusal:
                status, body = refusal.status, refusal.body()
            conn.execute("UPDATE idempotency_keys SET status_code = %s, response = %s WHERE key = %s",
                         (status, Jsonb(body), key))
            return status, body, False
    except (errors.LockNotAvailable, errors.DeadlockDetected, errors.SerializationFailure) as e:
        raise Retryable(str(e).splitlines()[0]) from e
