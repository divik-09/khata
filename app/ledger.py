"""The ledger itself. Every function runs inside a database transaction the caller opened.

How a movement of money stays correct when many requests run at once:
  1. Lock both account rows (SELECT ... FOR UPDATE), always in ascending id order.
     Anyone else touching either account now waits, and because everyone locks in the
     same order two requests can never wait on each other in a circle (deadlock).
  2. Read the balance only after holding the lock, so it cannot change underneath us.
  3. Write one transaction row, two entries that sum to zero, and both new balances.
  4. Commit. Either all of it is saved or none of it is.
"""
from uuid import UUID

from psycopg import Connection

from . import config
from .errors import LedgerError


def _account(row: dict) -> dict:
    return {"id": row["id"], "name": row["name"], "kind": row["kind"], "balance": row["balance"],
            "created_at": row["created_at"].isoformat()}


def _txn(row: dict) -> dict:
    return {"id": str(row["id"]), "kind": row["kind"], "amount": row["amount"],
            "debit_account": row["debit_account"], "credit_account": row["credit_account"],
            "refund_of": str(row["refund_of"]) if row["refund_of"] else None,
            "note": row["note"], "created_at": row["created_at"].isoformat()}


def create_account(conn: Connection, name: str) -> dict:
    row = conn.execute("INSERT INTO accounts (name) VALUES (%s) RETURNING *", (name,)).fetchone()
    return _account(row)


def get_account(conn: Connection, account_id: int) -> dict:
    row = conn.execute("SELECT * FROM accounts WHERE id = %s", (account_id,)).fetchone()
    if row is None:
        raise LedgerError(404, "account_not_found", f"Account {account_id} does not exist")
    return _account(row)


def get_transaction(conn: Connection, txn_id: UUID) -> dict:
    row = conn.execute("SELECT * FROM transactions WHERE id = %s", (txn_id,)).fetchone()
    if row is None:
        raise LedgerError(404, "transaction_not_found", f"Transaction {txn_id} does not exist")
    out = _txn(row)
    out["refunded"] = conn.execute(
        "SELECT coalesce(sum(amount), 0)::bigint AS s FROM transactions WHERE refund_of = %s", (txn_id,)).fetchone()["s"]
    return out


def statement(conn: Connection, account_id: int, after: int = 0, limit: int = 50) -> dict:
    """Entries for one account, oldest first. Pass the last entry id as `after` for the next page."""
    get_account(conn, account_id)
    rows = conn.execute(
        """SELECT e.id, e.amount, e.balance_after, e.created_at, t.id AS transaction_id, t.kind, t.note
           FROM entries e JOIN transactions t ON t.id = e.transaction_id
           WHERE e.account_id = %s AND e.id > %s ORDER BY e.id LIMIT %s""",
        (account_id, after, limit)).fetchall()
    items = [{"id": r["id"], "amount": r["amount"], "balance_after": r["balance_after"], "kind": r["kind"],
              "transaction_id": str(r["transaction_id"]), "note": r["note"],
              "created_at": r["created_at"].isoformat()} for r in rows]
    return {"entries": items, "next_after": items[-1]["id"] if len(items) == limit else None}


def move(conn: Connection, kind: str, debit: int, credit: int, amount: int,
         note: str | None = None, refund_of: UUID | None = None) -> dict:
    """Move `amount` paise from the debit account to the credit account."""
    if amount <= 0 or amount > config.MAX_AMOUNT:
        raise LedgerError(422, "invalid_amount", f"Amount must be between 1 and {config.MAX_AMOUNT} paise")
    if debit == credit:
        raise LedgerError(422, "same_account", "Cannot move money from an account to itself")

    # Step 1: lock both rows in id order.
    rows = conn.execute(
        "SELECT id, balance, allow_negative FROM accounts WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        ([debit, credit],)).fetchall()
    accounts = {r["id"]: r for r in rows}
    for account_id in (debit, credit):
        if account_id not in accounts:
            raise LedgerError(404, "account_not_found", f"Account {account_id} does not exist")

    # Step 2: check funds while holding the lock.
    payer = accounts[debit]
    if not payer["allow_negative"] and payer["balance"] < amount:
        raise LedgerError(409, "insufficient_funds",
                          f"Account {debit} has {payer['balance']} paise, needs {amount}")

    # Step 3: one transaction row, two entries, two balances.
    txn = conn.execute(
        """INSERT INTO transactions (kind, amount, debit_account, credit_account, refund_of, note)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
        (kind, amount, debit, credit, refund_of, note)).fetchone()
    debit_after = payer["balance"] - amount
    credit_after = accounts[credit]["balance"] + amount
    conn.execute(
        "INSERT INTO entries (transaction_id, account_id, amount, balance_after) VALUES (%s, %s, %s, %s), (%s, %s, %s, %s)",
        (txn["id"], debit, -amount, debit_after, txn["id"], credit, amount, credit_after))
    conn.execute(
        """UPDATE accounts SET balance = CASE id WHEN %s THEN %s ELSE %s END WHERE id IN (%s, %s)""",
        (debit, debit_after, credit_after, debit, credit))
    return _txn(txn)


def deposit(conn: Connection, account_id: int, amount: int, note: str | None = None) -> dict:
    return move(conn, "deposit", config.EXTERNAL_ACCOUNT, account_id, amount, note)


def withdraw(conn: Connection, account_id: int, amount: int, note: str | None = None) -> dict:
    return move(conn, "withdrawal", account_id, config.EXTERNAL_ACCOUNT, amount, note)


def transfer(conn: Connection, source: int, destination: int, amount: int, note: str | None = None) -> dict:
    for account_id in (source, destination):
        if account_id == config.EXTERNAL_ACCOUNT:
            raise LedgerError(422, "system_account", "Use deposits and withdrawals to move money in or out")
    return move(conn, "transfer", source, destination, amount, note)


def refund(conn: Connection, txn_id: UUID, amount: int | None = None, note: str | None = None) -> dict:
    """Send some or all of a transfer back. The total refunded can never exceed the original."""
    # Locking the original row makes refunds of the same transfer take turns,
    # so two simultaneous refunds cannot both see "nothing refunded yet".
    original = conn.execute("SELECT * FROM transactions WHERE id = %s FOR UPDATE", (txn_id,)).fetchone()
    if original is None:
        raise LedgerError(404, "transaction_not_found", f"Transaction {txn_id} does not exist")
    if original["kind"] != "transfer":
        raise LedgerError(422, "not_refundable", "Only transfers can be refunded")
    refunded = conn.execute(
        "SELECT coalesce(sum(amount), 0)::bigint AS s FROM transactions WHERE refund_of = %s", (txn_id,)).fetchone()["s"]
    remaining = original["amount"] - refunded
    if remaining == 0:
        raise LedgerError(409, "already_refunded", "This transfer has been fully refunded")
    amount = remaining if amount is None else amount
    if amount > remaining:
        raise LedgerError(409, "refund_exceeds_original", f"Only {remaining} paise of this transfer can still be refunded")
    return move(conn, "refund", original["credit_account"], original["debit_account"], amount, note, refund_of=txn_id)
