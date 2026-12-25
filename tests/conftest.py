"""Pin sizing for tests so they don't depend on the live defaults in config.py
(live: $80 margin / $300 sleeve; tests were written for $50 / $500)."""
import os

os.environ.setdefault("POSITION_MARGIN_USD", "50")
os.environ.setdefault("SLEEVE_USD", "500")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _offline_grid_ideas(monkeypatch):
    """Scheduler tests must not build a live movers board (network). Grid idea tests
    patch it back or call desk.grid_ideas directly."""
    try:
        from triggers import autoscan
        if not hasattr(autoscan, "_real_grid_section"):
            autoscan._real_grid_section = autoscan._grid_section
        monkeypatch.setattr(autoscan, "_grid_section", lambda: ("", []))
    except Exception:                                # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def _offline_team(monkeypatch):
    """Scheduler tests run the pre-team message path offline (they patch trade_digest.prepare
    and grid_ideas.section). tests/test_agents_team.py patches the team path back in."""
    try:
        from triggers import autoscan
        if not hasattr(autoscan, "_real_sections"):
            autoscan._real_sections = autoscan._sections
        monkeypatch.setattr(autoscan, "_sections", autoscan._legacy_sections)
    except Exception:                                # noqa: BLE001
        pass


import pytest


@pytest.fixture(autouse=True)
def _home_in_sydney_and_no_bybit_feed(monkeypatch):
    """Slot tests assume Sydney; the Bybit feed is opt in, so no test reaches the network."""
    import config
    from desk import bybit_board
    monkeypatch.setattr(config, "TRAVEL", [])
    real = bybit_board.fetch
    monkeypatch.setattr(bybit_board, "fetch", lambda c=None, **k: real(c, **k) if c is not None else (_ for _ in ()).throw(RuntimeError("no feed in tests")))
