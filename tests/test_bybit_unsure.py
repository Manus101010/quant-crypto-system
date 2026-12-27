"""Naming a bot by coin is refused when the app can't tell what went into it."""
from utils import bybit_eye


class _DB:
    def __init__(self, fresh):
        self.fresh, self.wrote = fresh, []

    def table(self, _name):
        return self

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def upsert(self, row):
        self.wrote.append(row)
        return self

    def execute(self):
        return type("R", (), {"data": [{"snapshot": {"fresh": self.fresh}}]})()


def test_coin_name_refused_when_unsure():
    db = _DB({"id": "open:unsure", "unsure": "many"})
    out = bybit_eye.answer("BTW short", db)
    assert "Paste the Bot ID of each open bot" in out
    assert db.wrote == []
