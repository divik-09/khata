"""Tests run against a real Postgres: locks, constraints and triggers are the thing being tested."""
import os
import uuid

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql://khata:khata@localhost:5432/khata_test")
os.environ.setdefault("POOL_MAX", "40")

import pytest
from fastapi.testclient import TestClient

from app import db
from app.api import app


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:   # runs migrations and opens the pool
        yield c


@pytest.fixture(autouse=True)
def clean(client):
    with db.pool().connection() as conn:
        conn.execute("TRUNCATE idempotency_keys, entries, transactions, accounts RESTART IDENTITY CASCADE")
        conn.execute("INSERT INTO accounts (name, kind, allow_negative) VALUES ('external', 'system', true)")


def key() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


@pytest.fixture
def api(client):
    """Small helpers so tests read like the scenario they describe."""
    class Api:
        http = client

        def account(self, name: str = "user", balance: int = 0) -> int:
            account_id = client.post("/accounts", json={"name": name}).json()["id"]
            if balance:
                assert client.post("/deposits", json={"account_id": account_id, "amount": balance}, headers=key()).status_code == 201
            return account_id

        def balance(self, account_id: int) -> int:
            return client.get(f"/accounts/{account_id}").json()["balance"]

        def transfer(self, source: int, destination: int, amount: int, headers: dict | None = None):
            return client.post("/transfers", json={"source": source, "destination": destination, "amount": amount},
                               headers=headers or key())

        def audit_ok(self) -> bool:
            report = client.get("/audit").json()
            assert report["ok"], [c for c in report["checks"] if not c["ok"]]
            return True

    return Api()
