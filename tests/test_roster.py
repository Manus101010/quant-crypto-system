import re
from agents import roster
from agents.specialists import team
from utils import bybit_eye, tg_commands


def test_roster_names_every_agent_and_helper():
    assert set(roster.FINDERS) == {a.name for a in team()}
    core = open("supabase/functions/overwatch/core.ts").read()
    line = next(l for l in core.splitlines() if l.startswith("const HELPERS"))
    assert set(roster.HELPERS) == set(re.findall(r'\["([^"]+)", "', line))


def test_team_command():
    for t in ("team", "Team?", "/team", "agents"):
        assert "Undertow" in bybit_eye.answer(t, object())
    out = tg_commands.handle("/team")
    assert "Overwatch" in out and len(out) < 4000 and "\u2014" not in out
