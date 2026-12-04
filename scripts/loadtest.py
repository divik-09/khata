"""Load test: hammer /transfers and report throughput, latency percentiles, and whether the books still balance.

    python -m scripts.loadtest --url http://localhost:8000 --seconds 20 --concurrency 32 --scenario spread
    python -m scripts.loadtest --scenario hot        # everyone pays one merchant: worst case for lock contention

Start the server first, e.g.  uvicorn app.api:app --workers 4
Numbers depend heavily on the machine. Quote them together with the machine they were measured on.
"""
import argparse
import asyncio
import random
import statistics
import time
import uuid

import httpx


def percentile(sorted_values: list[float], p: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * p))]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--concurrency", type=int, default=32, help="requests in flight at once")
    ap.add_argument("--accounts", type=int, default=200)
    ap.add_argument("--scenario", choices=["spread", "hot"], default="spread")
    ap.add_argument("--duplicates", type=float, default=0.05, help="share of requests sent twice with the same key")
    args = ap.parse_args()
    rng = random.Random(1)

    async with httpx.AsyncClient(base_url=args.url, timeout=30, limits=httpx.Limits(max_connections=args.concurrency)) as http:
        before = (await http.get("/audit")).json()["totals"]["transactions"]
        accounts = []
        for i in range(args.accounts):
            account_id = (await http.post("/accounts", json={"name": f"load-{i}"})).json()["id"]
            r = await http.post("/deposits", json={"account_id": account_id, "amount": 5_000_000},
                                headers={"Idempotency-Key": str(uuid.uuid4())})
            assert r.status_code == 201, r.text
            accounts.append(account_id)
        merchant = accounts[0]

        latencies: list[float] = []
        outcomes = {"ok": 0, "refused": 0, "retry_later": 0, "error": 0, "replays_checked": 0, "replay_mismatch": 0}
        deadline = time.perf_counter() + args.seconds

        async def worker() -> None:
            while time.perf_counter() < deadline:
                if args.scenario == "hot":
                    source, destination = rng.choice(accounts[1:]), merchant
                else:
                    source, destination = rng.sample(accounts, 2)
                body = {"source": source, "destination": destination, "amount": rng.randint(100, 50_000)}
                headers = {"Idempotency-Key": str(uuid.uuid4())}
                start = time.perf_counter()
                try:
                    r = await http.post("/transfers", json=body, headers=headers)
                except httpx.HTTPError:
                    outcomes["error"] += 1
                    continue
                latencies.append((time.perf_counter() - start) * 1000)
                if r.status_code == 201:
                    outcomes["ok"] += 1
                    if rng.random() < args.duplicates:      # a retry must return the same transaction
                        again = await http.post("/transfers", json=body, headers=headers)
                        outcomes["replays_checked"] += 1
                        if again.status_code != 201 or again.json()["id"] != r.json()["id"]:
                            outcomes["replay_mismatch"] += 1
                elif r.status_code == 409:
                    outcomes["refused"] += 1
                elif r.status_code == 503:
                    outcomes["retry_later"] += 1
                else:
                    outcomes["error"] += 1

        started = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(args.concurrency)))
        elapsed = time.perf_counter() - started

        audit = (await http.get("/audit", timeout=120)).json()
        written = audit["totals"]["transactions"] - before - args.accounts   # minus the setup deposits

    latencies.sort()
    print(f"scenario           {args.scenario} ({args.accounts} accounts, {args.concurrency} in flight, {elapsed:.1f}s)")
    print(f"transfers          {outcomes['ok']} committed, {outcomes['refused']} refused, "
          f"{outcomes['retry_later']} asked to retry, {outcomes['error']} errors")
    print(f"throughput         {outcomes['ok'] / elapsed:.0f} transfers/second")
    print(f"latency (ms)       p50 {percentile(latencies, 0.50):.1f}   p95 {percentile(latencies, 0.95):.1f}   "
          f"p99 {percentile(latencies, 0.99):.1f}   mean {statistics.mean(latencies):.1f}")
    print(f"duplicate retries  {outcomes['replays_checked']} sent, {outcomes['replay_mismatch']} returned a different result")
    print(f"exactly once       {written} transfers in the database vs {outcomes['ok']} confirmed to clients: "
          f"{'MATCH' if written == outcomes['ok'] else 'MISMATCH'}")
    print(f"audit              {'PASS' if audit['ok'] else 'FAIL'} ({audit['totals']['entries']} entries checked)")
    if not audit["ok"] or written != outcomes["ok"] or outcomes["replay_mismatch"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
