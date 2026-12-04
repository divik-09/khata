import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app import db
from tests.conftest import key


def count_transfers() -> int:
    with db.pool().connection() as conn:
        return conn.execute("SELECT count(*) AS n FROM transactions WHERE kind = 'transfer'").fetchone()["n"]


def test_money_requests_need_a_key(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    r = api.http.post("/transfers", json={"source": alice, "destination": bob, "amount": 100})
    assert r.status_code == 400 and api.balance(alice) == 1_000


def test_retry_returns_the_same_response_and_pays_once(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    headers = key()
    first = api.transfer(alice, bob, 400, headers)
    again = api.transfer(alice, bob, 400, headers)
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json()
    assert "idempotent-replayed" not in first.headers and again.headers["idempotent-replayed"] == "true"
    assert api.balance(alice) == 600 and count_transfers() == 1


def test_same_key_for_a_different_request_is_rejected(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    headers = key()
    api.transfer(alice, bob, 400, headers)
    r = api.transfer(alice, bob, 401, headers)
    assert r.status_code == 422 and r.json()["error"]["code"] == "idempotency_key_reused"
    assert api.balance(alice) == 600


def test_a_refusal_is_also_remembered(api):
    """A retry must get the original answer even if the situation has changed since."""
    alice, bob = api.account("alice"), api.account("bob")
    headers = key()
    assert api.transfer(alice, bob, 500, headers).status_code == 409        # no money yet
    api.http.post("/deposits", json={"account_id": alice, "amount": 500}, headers=key())
    replay = api.transfer(alice, bob, 500, headers)
    assert replay.status_code == 409 and replay.headers["idempotent-replayed"] == "true"
    assert api.balance(alice) == 500 and count_transfers() == 0


def test_thirty_simultaneous_copies_of_one_request_pay_once(api):
    alice, bob = api.account("alice", 100_000), api.account("bob")
    headers, copies = key(), 30
    barrier = Barrier(copies)

    def send(_):
        barrier.wait()
        return api.transfer(alice, bob, 700, headers)

    with ThreadPoolExecutor(copies) as pool:
        responses = list(pool.map(send, range(copies)))

    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1                    # everyone got the same transaction
    assert sum("idempotent-replayed" not in r.headers for r in responses) == 1
    assert api.balance(alice) == 99_300 and api.balance(bob) == 700 and count_transfers() == 1
    assert api.audit_ok()


def test_deposit_and_refund_are_idempotent_too(api):
    alice, bob = api.account("alice"), api.account("bob")
    headers = key()
    for _ in range(3):
        api.http.post("/deposits", json={"account_id": alice, "amount": 900}, headers=headers)
    assert api.balance(alice) == 900
    txn = api.transfer(alice, bob, 900).json()["id"]
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    for _ in range(3):
        api.http.post(f"/transfers/{txn}/refunds", json={"amount": 300}, headers=headers)
    assert (api.balance(alice), api.balance(bob)) == (300, 600)
