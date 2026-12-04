# Results

## Important

The numbers below were measured in the small sandbox this project was built in: **one shared virtual
CPU** (Intel Xeon 2.1 GHz), 3 GB RAM, with Postgres 16, two API worker processes and the load generator
all competing for that one core. They show the system is correct under load, not how fast it can go.

**Re-run everything on your own machine and quote those numbers, with the machine named.**

## Correctness under load (sandbox run)

| Scenario | Committed | Throughput | p50 | p95 | p99 | Exactly once | Audit |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- |
| Spread: random pairs among 100 accounts, 16 in flight, 15 s | 2,775 | 184 / s | 37 ms | 274 ms | 470 ms | 2,775 in database = 2,775 confirmed | PASS |
| Hot: everyone pays one merchant, 16 in flight, 15 s | 2,699 | 179 / s | 39 ms | 290 ms | 510 ms | 2,699 in database = 2,699 confirmed | PASS |

In both runs about 5% of successful requests were deliberately sent a second time with the same key
(145 and 120 retries). Every one returned the original transaction.

## Chaos run (sandbox)

`python -m scripts.chaos --kills 8 --clients 8`: eight clients pay continuously and retry any failure
with the same key, while the server is killed with SIGKILL four times and all database sessions are cut
four times.

| Measure | Value |
| :--- | :--- |
| Payments sent | 473 |
| Retries the clients had to make | 1,148 |
| Payments confirmed to clients | 473, with 473 distinct transaction ids |
| Transfers in the database | 473 |
| Final balances | Every account matched what the confirmed payments imply |
| Audit | PASS |

No payment was lost and none was applied twice.

## Tests

28 tests pass against Postgres 16. The suite was run three times in a row with the same result.
Three deliberate bugs were introduced to check the tests have teeth:

| Bug introduced | Tests that failed |
| :--- | :--- |
| Removed the row lock on accounts | Overdraw race, opposite transfers, ring transfers, random storm |
| Locked accounts in request order instead of id order | Opposite transfers, ring transfers, random storm (deadlocks) |
| Removed the lock on the original transfer during refund | Simultaneous refunds (over-refunded) |

## Your machine

Run `make run`, then `make load` and `make load-hot`, then `make chaos`. Try `--concurrency` 8, 32
and 128 and note where throughput stops rising.

| Machine (CPU, RAM) | Workers | Scenario | In flight | Throughput | p50 | p99 | Audit |
| :--- | ---: | :--- | ---: | ---: | ---: | ---: | :--- |
| | | spread | | | | | |
| | | hot | | | | | |
