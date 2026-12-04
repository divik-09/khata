# Khata: a double-entry payments ledger

A small backend that moves money between accounts the way a wallet or UPI app must: nothing is ever
created or lost, a retried request never pays twice, and a crash at any moment leaves the books balanced.
("Khata" is Hindi for an account book.)

FastAPI, Postgres, raw SQL. About 550 lines of application code and SQL, and 28 tests.

## What it guarantees, and what proves it

| Guarantee | How it is enforced | Proof |
| :--- | :--- | :--- |
| Money is conserved | Every transaction is two entries that sum to zero; a database trigger refuses to commit otherwise | `tests/test_integrity.py`, `/audit` |
| No overdrafts, even under a race | Both account rows are locked before the balance is read; a CHECK constraint backs it up | 50 simultaneous payments against funds for 10: exactly 10 succeed |
| No deadlocks | Rows are always locked in ascending id order | Opposite and ring-shaped transfers fired at once all succeed |
| A retry never pays twice | The idempotency key and the money movement commit in one database transaction | 30 simultaneous copies of one request produce one transaction |
| A crash loses nothing and duplicates nothing | Same single transaction: either all of it is saved or none | `scripts/chaos.py` kills the server and cuts database sessions under load |
| Refunds never exceed the original | The original transfer row is locked while a refund is decided | 10 simultaneous refunds: exactly the 3 that fit succeed |
| History cannot be rewritten | Triggers reject UPDATE and DELETE on entries and transactions | `tests/test_integrity.py` |

Each concurrency test was checked the hard way: removing the relevant lock makes it fail.

## API

Amounts are whole paise (Rs 1 = 100 paise). Every request that moves money needs an `Idempotency-Key` header.

| Method and path | What it does |
| :--- | :--- |
| `POST /accounts` | Open an account |
| `GET /accounts/{id}` | Balance |
| `GET /accounts/{id}/entries` | Statement with running balance, paged |
| `POST /deposits`, `POST /withdrawals` | Money in from, or out to, the outside world |
| `POST /transfers` | Pay another account |
| `POST /transfers/{id}/refunds` | Refund all or part of a transfer |
| `GET /transactions/{id}` | One transaction and how much of it has been refunded |
| `GET /audit` | Reconcile the whole ledger; 200 if consistent, 500 if not |

```bash
curl -X POST localhost:8000/accounts -H 'content-type: application/json' -d '{"name":"alice"}'
curl -X POST localhost:8000/deposits -H 'content-type: application/json' -H 'Idempotency-Key: dep-1' \
     -d '{"account_id":2,"amount":50000}'
curl -X POST localhost:8000/transfers -H 'content-type: application/json' -H 'Idempotency-Key: pay-1' \
     -d '{"source":2,"destination":3,"amount":20000}'
curl localhost:8000/audit
```

Send the transfer a second time with the same key: you get the same response with an
`Idempotent-Replayed: true` header, and no money moves.

## Run it

You need Docker and Python 3.12.

```bash
make db                                  # Postgres, plus the test database
pip install -r requirements-dev.txt
make test                                # 28 tests
make run                                 # API on :8000, docs at /docs
make load                                # in a second terminal
make chaos                               # starts its own server on :8099
```

## Results

See `docs/RESULTS.md` for measured throughput, latency and the chaos run, and for a table to fill
in with your own machine's numbers.

## Read next

- `docs/DESIGN.md`: the decisions and the reasons, including what was deliberately left out.
- `docs/INTERVIEW.md`: the questions this project invites, with answers.

## Not included (on purpose)

- Authentication and per-user permissions. This is the ledger core that would sit behind an API gateway.
- Two-step payments (authorise now, capture later), multiple currencies, fees, and interest.
- Expiry of old idempotency keys. In production they would be deleted after a day or so.
- The Docker image and the CI workflow were written but not run in the environment this was built in.
