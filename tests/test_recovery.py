"""What is left behind when something dies part-way through a transfer."""
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app import config, db, idempotency, ledger


def test_connection_killed_mid_transfer_leaves_no_trace(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")

    # A transfer that has written everything but not yet committed...
    doomed = psycopg.connect(config.DATABASE_URL, row_factory=dict_row)
    doomed.execute("BEGIN")
    ledger.transfer(doomed, alice, bob, 600)
    pid = doomed.info.backend_pid
    assert (api.balance(alice), api.balance(bob)) == (1_000, 0)       # ...is invisible to everyone else

    # ...and then its database session is killed, as in a server crash or power cut.
    with db.pool().connection() as conn:
        conn.execute("SELECT pg_terminate_backend(%s)", (pid,))
    with pytest.raises(psycopg.OperationalError):
        doomed.execute("COMMIT")

    assert (api.balance(alice), api.balance(bob)) == (1_000, 0)
    assert api.audit_ok()
    assert api.transfer(alice, bob, 600).status_code == 201           # its locks died with it


def test_crash_before_commit_then_retry_pays_exactly_once(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    key, fp = str(uuid.uuid4()), idempotency.fingerprint("POST", "/transfers", {"x": 1})

    def crash_after_moving_money(conn):
        ledger.transfer(conn, alice, bob, 600)
        raise SystemError("process died before commit")

    with pytest.raises(SystemError):
        idempotency.run(db.pool(), key, fp, crash_after_moving_money)
    assert (api.balance(alice), api.balance(bob)) == (1_000, 0)       # neither the key nor the money was saved

    status, body, replayed = idempotency.run(db.pool(), key, fp, lambda conn: ledger.transfer(conn, alice, bob, 600))
    assert (status, replayed) == (201, False)                         # the retry is treated as a first attempt
    status, again, replayed = idempotency.run(db.pool(), key, fp, lambda conn: ledger.transfer(conn, alice, bob, 600))
    assert (status, replayed, again) == (201, True, body)             # and a further retry is a replay
    assert (api.balance(alice), api.balance(bob)) == (400, 600)
    assert api.audit_ok()


def test_lock_wait_gives_up_cleanly_and_can_be_retried(api, monkeypatch):
    """If an account is locked for too long the request fails fast with 503 instead of hanging."""
    monkeypatch.setattr(config, "LOCK_TIMEOUT", "200ms")
    alice, bob = api.account("alice", 1_000), api.account("bob")
    headers = {"Idempotency-Key": str(uuid.uuid4())}

    blocker = psycopg.connect(config.DATABASE_URL)
    blocker.execute("BEGIN")
    blocker.execute("SELECT 1 FROM accounts WHERE id = %s FOR UPDATE", (alice,))
    try:
        r = api.transfer(alice, bob, 100, headers)
        assert r.status_code == 503 and r.json()["error"]["code"] == "try_again"
    finally:
        blocker.rollback()
        blocker.close()

    assert api.transfer(alice, bob, 100, headers).status_code == 201  # same key, now succeeds, once
    assert api.balance(alice) == 900
