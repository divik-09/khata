"""Many requests at the same instant. Each test would fail if the locking were wrong."""
import random
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tests.conftest import key


def together(jobs):
    """Start every job at the same moment and collect the responses."""
    barrier = Barrier(len(jobs))

    def run(job):
        barrier.wait()
        return job()

    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(run, jobs))


def test_fifty_payments_race_for_money_that_covers_ten(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    responses = together([lambda: api.transfer(alice, bob, 100)] * 50)
    codes = [r.status_code for r in responses]
    assert codes.count(201) == 10 and codes.count(409) == 40
    assert (api.balance(alice), api.balance(bob)) == (0, 1_000)
    assert api.audit_ok()


def test_opposite_transfers_do_not_deadlock(api):
    alice, bob = api.account("alice", 50_000), api.account("bob", 50_000)
    jobs = [(lambda: api.transfer(alice, bob, 10)) if i % 2 else (lambda: api.transfer(bob, alice, 10)) for i in range(40)]
    assert {r.status_code for r in together(jobs)} == {201}
    assert (api.balance(alice), api.balance(bob)) == (50_000, 50_000)


def test_a_ring_of_transfers_does_not_deadlock(api):
    """1 pays 2, 2 pays 3, ... 6 pays 1, all at once: the classic recipe for a circular wait."""
    ring = [api.account(f"u{i}", 10_000) for i in range(6)]
    jobs = [(lambda a=ring[i], b=ring[(i + 1) % 6]: api.transfer(a, b, 250)) for i in range(6)] * 6
    assert {r.status_code for r in together(jobs)} == {201}
    assert [api.balance(a) for a in ring] == [10_000] * 6
    assert api.audit_ok()


def test_simultaneous_refunds_cannot_exceed_the_original(api):
    # The shop has plenty of other money, so only the refund limit can stop an over-refund.
    alice, shop = api.account("alice", 1_000), api.account("shop", 50_000)
    txn = api.transfer(alice, shop, 1_000).json()["id"]
    responses = together([lambda: api.http.post(f"/transfers/{txn}/refunds", json={"amount": 300}, headers=key())] * 10)
    assert [r.status_code for r in responses].count(201) == 3      # 3 x 300 fits in 1,000; a 4th would not
    assert (api.balance(alice), api.balance(shop)) == (900, 50_100)
    assert api.http.get(f"/transactions/{txn}").json()["refunded"] == 900
    assert api.audit_ok()


def test_random_storm_keeps_the_books_balanced(api):
    """600 random operations from 16 threads, including overdraw attempts and duplicate retries."""
    rng = random.Random(42)
    accounts = [api.account(f"u{i}", 20_000) for i in range(12)]
    deposited = 12 * 20_000
    transfers: list[str] = []

    def op():
        roll = rng.random()
        a, b = rng.sample(accounts, 2)
        if roll < 0.70:
            headers = key()
            r = api.transfer(a, b, rng.randint(1, 9_000), headers)
            if r.status_code == 201:
                transfers.append(r.json()["id"])
                if rng.random() < 0.3:                      # a nervous client sends it again
                    assert api.transfer(a, b, r.json()["amount"], headers).json()["id"] == r.json()["id"]
            return r
        if roll < 0.85 and transfers:
            return api.http.post(f"/transfers/{rng.choice(transfers)}/refunds", json={"amount": rng.randint(1, 4_000)}, headers=key())
        return api.http.post("/withdrawals", json={"account_id": a, "amount": rng.randint(1, 15_000)}, headers=key())

    with ThreadPoolExecutor(16) as pool:
        responses = list(pool.map(lambda _: op(), range(600)))

    assert {r.status_code for r in responses} <= {201, 409}       # success or a clean refusal, nothing else
    report = api.http.get("/audit").json()
    assert report["ok"], report
    withdrawn = sum(r.json()["amount"] for r in responses if r.status_code == 201 and r.json()["kind"] == "withdrawal")
    assert report["totals"]["user_money"] == deposited - withdrawn == -api.balance(1)
    assert all(api.balance(a) >= 0 for a in accounts)
