"""Read only: which recent research fires got a trade message plan, a skip, or nothing."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triggers import db as tdb  # noqa: E402

rows = tdb.get_triggers_since("2026-11-23T00:00:00", statuses=("fired",))
for t in sorted(rows, key=lambda r: r.get("fired_at") or ""):
    plan = tdb.get_state(f"plan:{t['id']}")
    skip = tdb.get_state(f"digest_skip:{t['id']}")
    cond = json.loads(t.get("condition_json") or "{}")
    print("DIGESTCHK", t["id"], t["symbol"], (t.get("fired_at") or "")[:16], "quiet" if cond.get("quiet") else "loud",
          "capped" if cond.get("basket_cap") else "", "PLAN" if plan else ("SKIP" if skip else "NONE"),
          (json.loads(plan).get("at", "")[:16] if plan else ""))
for k in ("digest:15:30", "digest:19:00", "brief:daily"):
    print("DIGESTCHK state", k, tdb.get_state(k))
