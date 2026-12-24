"""Read only: what would the grid agents send right now, and why not."""
import os, sys, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agents.base import Market
from agents.specialists import Undertow, Tipover, Tailwind
from agents.sentinel import Sentinel
from desk import grid_ideas as G
m = Market(dt.datetime.utcnow())
print("long gate:", m.long_gate, "| BTC 4h up:", G._btc4_up(), "| grid long gate:", m.grid_long_gate)
b = m.board()
for r in b["rows"]:
    print(f"{r['side']:6} {r['base']:10} {r.get('pct',0):+6.1f}% {r['state']:15} {r.get('score')}")
ideas = []
for a in (Undertow(), Tipover(), Tailwind()):
    got = a.hunt(m); ideas += got
    print(a.name, [(i.coin, i.side, i.leverage, i.lo, i.hi, i.stop, i.worst_loss) for i in got])
rv = Sentinel().review(ideas, m)
print("approved:", [(i.agent, i.coin) for i in rv.approved])
print("blocked:", [(i.coin, r) for i, r in rv.blocked])
print("size skips:", m.grid_skips)
