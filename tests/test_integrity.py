"""The database refuses bad writes on its own, even if application code is bypassed."""
import psycopg
import pytest

from app import db


def test_unbalanced_entries_cannot_commit(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    with pytest.raises(psycopg.errors.CheckViolation, match="do not sum to zero"):
        with db.pool().connection() as conn, conn.transaction():
            txn = conn.execute(
                "INSERT INTO transactions (kind, amount, debit_account, credit_account) VALUES ('transfer', 500, %s, %s) RETURNING id",
                (alice, bob)).fetchone()["id"]
            conn.execute("INSERT INTO entries (transaction_id, account_id, amount, balance_after) VALUES (%s, %s, -500, 500)", (txn, alice))
            conn.execute("INSERT INTO entries (transaction_id, account_id, amount, balance_after) VALUES (%s, %s, 499, 499)", (txn, bob))
    with db.pool().connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM transactions WHERE kind = 'transfer'").fetchone()["n"] == 0


@pytest.mark.parametrize("sql", [
    "UPDATE entries SET amount = amount + 1",
    "DELETE FROM entries",
    "UPDATE transactions SET amount = amount + 1",
    "DELETE FROM transactions",
])
def test_history_cannot_be_edited_or_deleted(api, sql):
    api.account("alice", 1_000)
    with pytest.raises(psycopg.errors.RestrictViolation, match="immutable"):
        with db.pool().connection() as conn:
            conn.execute(sql)


def test_database_refuses_an_overdraft(api):
    alice = api.account("alice", 1_000)
    with pytest.raises(psycopg.errors.CheckViolation, match="balance_not_negative"):
        with db.pool().connection() as conn:
            conn.execute("UPDATE accounts SET balance = -1 WHERE id = %s", (alice,))


def test_audit_catches_a_tampered_balance(api):
    alice = api.account("alice", 1_000)
    assert api.audit_ok()
    with db.pool().connection() as conn:
        conn.execute("UPDATE accounts SET balance = balance + 1 WHERE id = %s", (alice,))   # one stray paisa
    r = api.http.get("/audit")
    failed = {c["name"] for c in r.json()["checks"] if not c["ok"]}
    assert r.status_code == 500
    assert failed == {"balances_match_entries", "running_balances_are_consistent", "money_is_conserved"}
