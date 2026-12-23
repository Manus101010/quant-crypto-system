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
