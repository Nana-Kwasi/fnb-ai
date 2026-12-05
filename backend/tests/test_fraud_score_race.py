"""A retried fraud call racing the original must get the original's decision, not a 500."""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from app.routers import fraud


class _DB:
    def __init__(self):
        self.rolled_back = False

    async def commit(self):
        raise IntegrityError("insert", {}, Exception("duplicate key value violates unique constraint uq_idempotency_scope_key"))

    async def rollback(self):
        self.rolled_back = True


def test_concurrent_retry_replays_first_decision(monkeypatch):
    first = {"decision": "APPROVE", "fraud_score": 0.02}

    async def replay(db, tenant_id, payload):
        return first

    monkeypatch.setattr(fraud, "_replay_fraud_score", replay)
    db = _DB()
    out = asyncio.run(fraud._commit_or_replay(db, "bank-1", SimpleNamespace(transaction_id="t-1")))
    assert out == first and db.rolled_back


def test_unrelated_integrity_error_still_raises(monkeypatch):
    async def replay(db, tenant_id, payload):
        return None

    monkeypatch.setattr(fraud, "_replay_fraud_score", replay)
    with pytest.raises(IntegrityError):
        asyncio.run(fraud._commit_or_replay(_DB(), "bank-1", SimpleNamespace(transaction_id="t-2")))
