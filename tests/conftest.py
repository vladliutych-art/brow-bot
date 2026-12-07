import importlib.util
import os
from datetime import datetime
from pathlib import Path

import pytest

for name in ("BOT_TOKEN", "MASTER_CODE", "WEBHOOK_SECRET", "CRON_KEY"):
    os.environ.setdefault(name, f"test-{name.lower()}")
os.environ.setdefault("DATABASE_URL", "postgresql://localhost/unused")

_spec = importlib.util.spec_from_file_location("bot", Path(__file__).resolve().parent.parent / "api" / "index.py")
bot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bot)


class FakeDB:
    """Подменяет q(): отдаёт заранее заданные брони и закрытые часы, запоминает запросы."""

    def __init__(self):
        self.bookings = []
        self.blocks = []
        self.master = None
        self.queries = []

    def add_booking(self, start, dur, **extra):
        row = {"id": len(self.bookings) + 1, "start": start, "dur": dur, "status": "confirmed",
               "service": "cor", "user_id": 100, "name": "Анна", "phone": "+375291234567",
               "comment": "", **extra}
        self.bookings.append(row)
        return row

    def __call__(self, sql, params=(), one=False):
        self.queries.append((sql, params))
        if "FROM settings" in sql:
            return {"value": str(self.master)} if self.master and one else None
        if "FROM states" in sql:
            return None
        if "FROM blocks" in sql:
            return list(self.blocks)
        if sql.startswith("SELECT") and "FROM bookings" in sql:
            return [b for b in self.bookings if b["status"] in ("pending", "confirmed")]
        return 0


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(bot, "q", fake)
    return fake


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(bot, "tg", lambda method, **params: calls.append((method, params)))
    return calls


@pytest.fixture
def clock(monkeypatch):
    def set_now(value):
        monkeypatch.setattr(bot, "now", lambda: datetime.fromisoformat(value))

    set_now("2026-12-07T09:00")
    return set_now
