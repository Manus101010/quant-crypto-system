"""Read only: why did (or didn't) the grid ideas send? Prints the board and each drop reason."""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from desk import grid_ideas as G, movers as M
uni = G.bybit_universe()
print("bybit universe:", None if uni is None else len(uni))
for n in (5, 15):
    b = M.board(n, universe=uni, store=False) if "store" in M.board.__code__.co_varnames else M.board(n, universe=uni)
    print(f"\n=== top {n} gainers/losers ===")
    for r in b["rows"]:
        print(f"{r['side']:6} {r['base']:12} {r.get('pct', 0):+6.1f}%  {r['state']:16} score {r.get('score')}  up4={r.get('up4')}  {r.get('why','')[:90]}")
    sel = G.select(b, longs_ok=G._longs_ok(), recent={})
    print("ideas:", [(i["coin"], i["mode"], i.get("leverage"), i.get("lo"), i.get("hi"), i.get("stop")) for i in sel["ideas"]])
    print("skips:", sel["skips"])
    print("watch:", [w["base"] for w in sel["watch"]])
print("\nrecent index:", (G.load_index() or [])[-5:])
