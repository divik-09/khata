from tests.conftest import key


def test_deposit_transfer_withdraw(api):
    alice, bob = api.account("alice", 50_000), api.account("bob")
    r = api.transfer(alice, bob, 20_000)
    assert r.status_code == 201 and r.json()["kind"] == "transfer" and r.json()["amount"] == 20_000
    assert (api.balance(alice), api.balance(bob)) == (30_000, 20_000)

    r = api.http.post("/withdrawals", json={"account_id": bob, "amount": 5_000}, headers=key())
    assert r.status_code == 201 and api.balance(bob) == 15_000
    assert api.balance(1) == -45_000          # the outside world has put in 50,000 and taken out 5,000
    assert api.audit_ok()


def test_insufficient_funds_moves_nothing(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    r = api.transfer(alice, bob, 1_001)
    assert r.status_code == 409 and r.json()["error"]["code"] == "insufficient_funds"
    assert (api.balance(alice), api.balance(bob)) == (1_000, 0)
    assert api.http.post("/withdrawals", json={"account_id": bob, "amount": 1}, headers=key()).status_code == 409


def test_exact_balance_can_be_spent(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    assert api.transfer(alice, bob, 1_000).status_code == 201 and api.balance(alice) == 0


def test_refusals(api):
    alice, bob = api.account("alice", 1_000), api.account("bob")
    assert api.transfer(alice, alice, 100).json()["error"]["code"] == "same_account"
    assert api.transfer(alice, 999, 100).status_code == 404
    assert api.transfer(1, alice, 100).json()["error"]["code"] == "system_account"   # no minting through /transfers
    assert api.transfer(alice, bob, 10_000_001).json()["error"]["code"] == "invalid_amount"
    for bad in (0, -5, 10.5, "100"):                                                 # whole positive paise only
        assert api.http.post("/transfers", json={"source": alice, "destination": bob, "amount": bad}, headers=key()).status_code == 422
    assert api.balance(alice) == 1_000 and api.audit_ok()


def test_statement_shows_running_balance_and_pages(api):
    alice, bob = api.account("alice", 10_000), api.account("bob")
    for amount in (1_000, 2_000, 3_000):
        api.transfer(alice, bob, amount)
    page = api.http.get(f"/accounts/{alice}/entries?limit=2").json()
    assert [(e["amount"], e["balance_after"]) for e in page["entries"]] == [(10_000, 10_000), (-1_000, 9_000)]
    rest = api.http.get(f"/accounts/{alice}/entries?limit=2&after={page['next_after']}").json()
    assert [(e["amount"], e["balance_after"]) for e in rest["entries"]] == [(-2_000, 7_000), (-3_000, 4_000)]
    assert api.http.get("/accounts/999/entries").status_code == 404


def test_refund_full_partial_and_limits(api):
    alice, shop = api.account("alice", 10_000), api.account("shop")
    txn = api.transfer(alice, shop, 6_000).json()["id"]

    r = api.http.post(f"/transfers/{txn}/refunds", json={"amount": 2_500}, headers=key())
    assert r.status_code == 201 and r.json()["kind"] == "refund" and r.json()["refund_of"] == txn
    assert (api.balance(alice), api.balance(shop)) == (6_500, 3_500)

    assert api.http.post(f"/transfers/{txn}/refunds", json={"amount": 3_501}, headers=key()).json()["error"]["code"] == "refund_exceeds_original"
    r = api.http.post(f"/transfers/{txn}/refunds", json={}, headers=key())          # no amount: refund what is left
    assert r.json()["amount"] == 3_500 and (api.balance(alice), api.balance(shop)) == (10_000, 0)
    assert api.http.post(f"/transfers/{txn}/refunds", json={}, headers=key()).json()["error"]["code"] == "already_refunded"
    assert api.http.get(f"/transactions/{txn}").json()["refunded"] == 6_000

    refund_id = r.json()["id"]
    assert api.http.post(f"/transfers/{refund_id}/refunds", json={}, headers=key()).json()["error"]["code"] == "not_refundable"
    assert api.audit_ok()


def test_refund_needs_the_recipient_to_still_have_the_money(api):
    alice, shop, other = api.account("alice", 5_000), api.account("shop"), api.account("other")
    txn = api.transfer(alice, shop, 5_000).json()["id"]
    api.transfer(shop, other, 4_000)                      # the shop has spent most of it
    r = api.http.post(f"/transfers/{txn}/refunds", json={}, headers=key())
    assert r.status_code == 409 and r.json()["error"]["code"] == "insufficient_funds"
    assert api.audit_ok()
