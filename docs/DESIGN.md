# Design

## The model

- **Accounts** hold a cached balance. **Transactions** record that money moved. **Entries** are the
  truth: each transaction writes one negative entry (debit) and one positive entry (credit).
- An account's balance must always equal the sum of its entries. All balances together must equal zero.
- Account 1, "external", stands for the outside world. A deposit moves money from external to a user, a
  withdrawal moves it back. External is the only account allowed below zero. This is what lets
  "all balances sum to zero" hold at every moment, which makes corruption easy to detect.
- Amounts are integer paise in `bigint` columns. Floating point cannot represent 0.1 exactly, so it is
  never used for money. The API rejects `10.5` and `"100"`.

## Decision 1: lock the rows, in a fixed order

A transfer must read a balance, decide, and write. If two transfers interleave between the read and the
write, both can spend the same money. The transfer therefore takes a row lock on both accounts
(`SELECT ... FOR UPDATE`) before reading, so a competing transfer waits its turn.

Locking two rows invites deadlock: A-to-B locks A then wants B, while B-to-A locks B then wants A.
Locking in ascending id order removes the possibility, because no two requests ever hold locks in
opposite orders.

**Alternatives considered**

- *Serializable isolation with retries.* Correct, but under contention many transactions abort and
  retry. Explicit locks make waiting orderly and the behaviour easy to reason about.
- *Optimistic versioning* (add a version column, retry on conflict). Good when conflicts are rare;
  poor for a busy merchant account where every payment conflicts.
- *A single atomic `UPDATE ... WHERE balance >= amount`.* Works for the debit alone, but the refund
  limit and the running balance need a read-then-write anyway.

## Decision 2: idempotency key and money in one transaction

The client sends an `Idempotency-Key`. The server inserts the key and performs the transfer inside one
database transaction, and stores the response on the key row before committing.

- Committed: the money moved once; any retry finds the key and gets the stored response.
- Not committed (crash, timeout, kill): neither key nor money exists; the retry starts fresh.

There is no "in progress" state to recover, and no window where the money moved but the key did not.
Two simultaneous requests with the same key are serialised by the unique index: the second INSERT waits
for the first transaction, then sees the conflict and replays.

Business refusals (insufficient funds) are stored too, using a savepoint: the attempt is rolled back,
the key row and the refusal are kept. A retry gets the same refusal even if the balance has since changed.

The key is bound to a fingerprint of the request. Reusing a key for a different request is rejected,
so a client bug cannot silently return the wrong payment's response.

## Decision 3: the database enforces the invariants too

Application code can have bugs, so the schema refuses bad states on its own:

| Rule | Mechanism |
| :--- | :--- |
| Entries of a transaction sum to zero | Deferred constraint trigger, checked at commit |
| User balances never negative | CHECK constraint |
| History is append-only | Triggers reject UPDATE and DELETE |
| Amounts positive, accounts distinct, refund links consistent | CHECK constraints |

Mistakes are corrected with a new transaction (a refund), never by editing history.

## Decision 4: an audit that trusts nothing

`GET /audit` recomputes everything from raw rows inside one REPEATABLE READ transaction, so it sees a
frozen snapshot while payments continue. It checks that every transaction balances and has the right
two entries, balances match entries, running balances line up, nothing is overdrawn, money is conserved,
no transfer is over-refunded, and every stored success points at a real transaction.

## Failure modes

| What fails | What happens |
| :--- | :--- |
| Server process killed mid-request | Postgres rolls back the open transaction. Client retries with the same key. |
| Database session dropped | Same. The API answers 503 and the pool reconnects. |
| Client times out after the server committed | Retry returns the stored response. No second payment. |
| An account stays locked too long | Waiting requests give up after `LOCK_TIMEOUT` with 503; nothing was written. |
| Same key sent for a different request | 422, nothing happens. |

## Known limits

- **Hot accounts.** All payments to one merchant take the same row lock, so they run one at a time.
  The usual fix is to append entries without touching the merchant's balance row and fold them into
  the balance in batches, trading an instantly-current balance for throughput.
- **One database.** There is no sharding or cross-database transfer. Those need a saga or two-phase commit.
- **The cached balance** is a convenience that the audit continuously verifies; entries are authoritative.
- **Audit cost** grows with the table. At scale it would run incrementally, from the last checked entry.
