# Explaining this project in an interview

Read `app/ledger.py`, `app/idempotency.py`, `migrations/001_init.sql` and `tests/test_concurrency.py`
until you could rewrite them. Then extend it yourself (ideas at the end), so that part is fully yours.

## Questions to expect

**Why double-entry?**
Every movement is recorded twice, once leaving and once arriving, and the two must cancel. A single
"balance" column can be wrong without anyone noticing; with entries, any corruption breaks an equation
that can be checked at any time.

**Two payments hit the same account at once. Walk me through it.**
Each takes a row lock on both accounts before reading the balance. The second waits until the first
commits, then reads the updated balance. Fifty simultaneous payments against funds for ten: exactly ten
succeed, forty get "insufficient funds", the balance ends at zero.

**How do you avoid deadlock?**
Always lock in ascending account id order. A deadlock needs two requests holding locks in opposite
orders; a global order makes that impossible. I verified it: locking in request order instead makes the
opposite-transfer and ring tests deadlock.

**The client's network drops after it sends a payment. What now?**
It retries with the same Idempotency-Key. The key and the payment were written in one database
transaction, so either both exist (the retry gets the stored response) or neither does (the retry runs
as the first attempt). There is no third state.

**What if the server dies after moving the money but before saving the key?**
It cannot be "after one but before the other": they commit together or not at all.

**Why store failures against the key?**
A retry should get the answer to the original request. If "insufficient funds" were not stored, a retry
after a deposit could succeed, and the client would have two different answers for one request.

**Why not serializable isolation?**
It is correct too, but conflicting transactions abort and must be retried; under contention on one
account most of them abort. Row locks make them queue instead.

**Where is the bottleneck?**
A hot account: every payment to one merchant waits on the same row lock. I would stop updating the
merchant's balance row per payment, append entries only, and fold them into the balance in batches.

**How do you know it survives a crash?**
A chaos script keeps clients paying while it kills the server with SIGKILL and cuts database sessions,
then checks that the number of transfers in the database equals the number confirmed to clients, that
every balance matches, and that the audit passes.

**How would you scale beyond one database?**
Shard accounts by id. Transfers within a shard stay as they are. Transfers across shards need a saga:
debit on one shard, credit on the other, with a compensating refund if the second step fails, all keyed
by the same idempotency key.

**Why raw SQL and not an ORM?**
The locking, the ordering and the constraints are the point of the project, and they are clearest when
the SQL is visible.

**What is missing for production?**
Authentication, key expiry, rate limits, metrics and alerting on the audit, incremental audit, and
two-step (authorise then capture) payments.

## Good extensions to build yourself

1. **Holds:** authorise an amount now (reserve it), capture or release it later.
2. **Key expiry:** a job that deletes idempotency keys older than 24 hours, with a test.
3. **Hot-account batching:** the fix described above, with before-and-after load numbers.
4. **Metrics:** a `/metrics` endpoint with request counts, latency histogram and lock-wait time.

## Resume lines, to fill in with your own measurements

- Built Khata, a double-entry payments ledger (FastAPI, Postgres) with row-level locking in a fixed order, idempotent requests, and database-enforced invariants; 28 tests including concurrency races.
- Verified exactly-once payments under failure: ___ payments with ___ client retries while the server was killed ___ times and database sessions were cut ___ times; no payment lost or duplicated.
- Load-tested at ___ transfers/second with p99 latency of ___ ms on ___ (machine), with a full reconciliation audit passing afterwards.

Use numbers from your own runs, and name the machine.
