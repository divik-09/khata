"""Reconciliation: prove the books are consistent, from the raw rows.

All checks run inside one REPEATABLE READ transaction, so they see a single frozen snapshot
of the database even while transfers keep committing.
"""
from psycopg import Connection, IsolationLevel
from psycopg_pool import ConnectionPool

CHECKS = [
    ("every_transaction_sums_to_zero",
     "Entries of each transaction add up to zero",
     "SELECT count(*) FROM (SELECT transaction_id FROM entries GROUP BY 1 HAVING sum(amount) <> 0) x"),
    ("every_transaction_has_matching_entries",
     "Each transaction has exactly one debit and one credit, for its amount, on its two accounts",
     """SELECT count(*) FROM transactions t WHERE
          (SELECT count(*) FROM entries e WHERE e.transaction_id = t.id) <> 2
          OR NOT EXISTS (SELECT 1 FROM entries e WHERE e.transaction_id = t.id AND e.account_id = t.debit_account AND e.amount = -t.amount)
          OR NOT EXISTS (SELECT 1 FROM entries e WHERE e.transaction_id = t.id AND e.account_id = t.credit_account AND e.amount = t.amount)"""),
    ("balances_match_entries",
     "Each account's stored balance equals the sum of its entries",
     """SELECT count(*) FROM accounts a
        WHERE a.balance <> (SELECT coalesce(sum(amount), 0) FROM entries e WHERE e.account_id = a.id)"""),
    ("running_balances_are_consistent",
     "Each account's latest entry shows the same balance as the account",
     """SELECT count(*) FROM accounts a
        JOIN LATERAL (SELECT balance_after FROM entries e WHERE e.account_id = a.id ORDER BY e.id DESC LIMIT 1) last ON true
        WHERE last.balance_after <> a.balance"""),
    ("no_overdrawn_accounts",
     "No user account is below zero",
     "SELECT count(*) FROM accounts WHERE NOT allow_negative AND balance < 0"),
    ("money_is_conserved",
     "All balances together add up to zero (nothing created or lost)",
     "SELECT CASE WHEN coalesce(sum(balance), 0) = 0 THEN 0 ELSE 1 END FROM accounts"),
    ("no_over_refunds",
     "No transfer has been refunded for more than its amount",
     """SELECT count(*) FROM transactions t
        WHERE t.kind = 'transfer' AND t.amount < (SELECT coalesce(sum(amount), 0) FROM transactions r WHERE r.refund_of = t.id)"""),
    ("every_stored_success_has_one_transaction",
     "Each idempotency key that reported success points at a transaction that exists",
     """SELECT count(*) FROM idempotency_keys k
        WHERE k.status_code = 201 AND k.response ? 'kind'
          AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.id = (k.response->>'id')::uuid)"""),
]


def run_checks(conn: Connection) -> dict:
    checks = []
    for name, description, sql in CHECKS:
        violations = conn.execute(sql).fetchone()
        violations = list(violations.values())[0] if isinstance(violations, dict) else violations[0]
        checks.append({"name": name, "description": description, "violations": violations, "ok": violations == 0})
    totals = conn.execute(
        """SELECT (SELECT count(*) FROM accounts) AS accounts, (SELECT count(*) FROM transactions) AS transactions,
                  (SELECT count(*) FROM entries) AS entries,
                  (SELECT coalesce(sum(balance), 0)::bigint FROM accounts WHERE kind = 'user') AS user_money""").fetchone()
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "totals": dict(totals)}


def audit(pool: ConnectionPool) -> dict:
    with pool.connection() as conn:
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        try:
            with conn.transaction():
                return run_checks(conn)
        finally:
            conn.isolation_level = None
            conn.read_only = None
