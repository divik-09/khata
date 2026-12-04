"""Chaos test: keep paying while the server is killed with SIGKILL and database sessions are cut,
then prove that every payment happened exactly once and the books balance.

    python -m scripts.chaos --kills 8 --clients 8

It starts its own server on port 8099 against DATABASE_URL. Clients behave like a phone on a bad
network: any failure or timeout is retried with the SAME Idempotency-Key until a real answer arrives.
"""
import argparse
import os
import random
import signal
import subprocess
import sys
import threading
import time
import uuid

import httpx
import psycopg

from app import config

PORT = 8099
URL = f"http://127.0.0.1:{PORT}"


def start_server() -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.api:app", "--port", str(PORT), "--workers", "2", "--log-level", "warning"],
        start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            if httpx.get(f"{URL}/healthz", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    raise SystemExit("server did not start")


def kill_server(proc: subprocess.Popen) -> None:
    os.killpg(proc.pid, signal.SIGKILL)   # no warning, no cleanup: like pulling the plug
    proc.wait()


def cut_database_sessions() -> int:
    with psycopg.connect(config.DATABASE_URL, autocommit=True) as conn:
        return conn.execute(
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()").fetchone()[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kills", type=int, default=8)
    ap.add_argument("--clients", type=int, default=8)
    ap.add_argument("--accounts", type=int, default=10)
    args = ap.parse_args()

    server = start_server()
    accounts, start_balance = [], 10_000_000
    for i in range(args.accounts):
        account_id = httpx.post(f"{URL}/accounts", json={"name": f"chaos-{i}"}).json()["id"]
        httpx.post(f"{URL}/deposits", json={"account_id": account_id, "amount": start_balance},
                   headers={"Idempotency-Key": str(uuid.uuid4())}).raise_for_status()
        accounts.append(account_id)

    confirmed: list[dict] = []          # every payment a client got a final 201 for
    stats = {"attempts": 0, "retries": 0, "refused": 0}
    lock, stop = threading.Lock(), threading.Event()

    def client(seed: int) -> None:
        rng = random.Random(seed)
        while not stop.is_set():
            source, destination = rng.sample(accounts, 2)
            body = {"source": source, "destination": destination, "amount": rng.randint(1, 20_000)}
            headers = {"Idempotency-Key": str(uuid.uuid4())}
            first = True
            while True:                 # retry the same key until the server gives a real answer
                with lock:
                    stats["attempts" if first else "retries"] += 1
                first = False
                try:
                    r = httpx.post(f"{URL}/transfers", json=body, headers=headers, timeout=3)
                    if r.status_code == 201:
                        with lock:
                            confirmed.append({**body, "id": r.json()["id"]})
                        break
                    if r.status_code == 409:
                        with lock:
                            stats["refused"] += 1
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)

    threads = [threading.Thread(target=client, args=(i,), daemon=True) for i in range(args.clients)]
    for t in threads:
        t.start()

    rng = random.Random(99)
    for round_no in range(1, args.kills + 1):
        time.sleep(rng.uniform(0.8, 2.0))
        if round_no % 2:
            kill_server(server)
            print(f"round {round_no}: server killed with SIGKILL after {len(confirmed)} confirmed payments; restarting")
            server = start_server()
        else:
            print(f"round {round_no}: cut {cut_database_sessions()} database sessions after {len(confirmed)} confirmed payments")
    time.sleep(1.5)
    stop.set()
    for t in threads:
        t.join(timeout=30)

    # ---- the verdict ----
    audit = httpx.get(f"{URL}/audit", timeout=60).json()
    expected = {a: start_balance for a in accounts}
    for p in confirmed:
        expected[p["source"]] -= p["amount"]
        expected[p["destination"]] += p["amount"]
    actual = {a: httpx.get(f"{URL}/accounts/{a}").json()["balance"] for a in accounts}
    with psycopg.connect(config.DATABASE_URL) as conn:
        in_db = conn.execute("SELECT count(*) FROM transactions WHERE kind = 'transfer' AND debit_account = ANY(%s)", (accounts,)).fetchone()[0]
    kill_server(server)

    unique_ids = len({p["id"] for p in confirmed})
    print(f"\nclients sent {stats['attempts']} payments and had to retry {stats['retries']} times; {stats['refused']} refused")
    print(f"confirmed to clients : {len(confirmed)} payments ({unique_ids} distinct transaction ids)")
    print(f"transfers in database: {in_db}")
    print(f"balances             : {'every account matches what the confirmed payments imply' if actual == expected else 'MISMATCH'}")
    print(f"audit                : {'PASS' if audit['ok'] else 'FAIL'}")
    ok = audit["ok"] and actual == expected and in_db == len(confirmed) == unique_ids
    print("RESULT               : " + ("no payment lost, none applied twice" if ok else "FAILED"))
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
