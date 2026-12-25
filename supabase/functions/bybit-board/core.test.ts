import test from "node:test"; import assert from "node:assert/strict";
import { candles, coins, pick, pool } from "./core.ts";
const inst = (symbol: string, x = {}) => ({ symbol, quoteCoin: "USDT", status: "Trading", contractType: "LinearPerpetual", isPreListing: false, symbolType: "", ...x });
const tick = (symbol: string, pct: number, turnover = 9e6) => ({ symbol, price24hPcnt: String(pct / 100), turnover24h: String(turnover), lastPrice: "2", fundingRate: "0.0001" });
test("only live USDT coin perps", () => assert.deepEqual([...coins([inst("CATIUSDT", { symbolType: "innovation" }), inst("TSLAUSDT", { symbolType: "stock" }), inst("SOXLUSDT", { symbolType: "ETF" }), inst("OLDUSDT", { status: "Closed" }), inst("BTCUSDT-27JAN27", { contractType: "LinearFutures" }), inst("BTCPERP", { quoteCoin: "USDC" }), inst("NEWUSDT", { isPreListing: true })])], ["CATIUSDT"]));
test("biggest movers first on each side, thin coins left out", () => {
  const t = [tick("A", 1), tick("BUSDT", 5), tick("CUSDT", 48), tick("DUSDT", -3), tick("EUSDT", -9), tick("FUSDT", 90, 1e5)];
  const p = pick(t, new Set(t.map((x) => x.symbol)), 2);
  assert.deepEqual(p.rows.map((r) => r.base), ["C", "B", "E", "D"]); assert.equal(p.seen, 5);
});
test("candles come out oldest first", () => assert.deepEqual(candles([["2", "1", "2", "1", "2", "5", "9.6"], ["1", "1", "1", "1", "1", "5", "8"]]).map((k) => k[0]), [1, 2]));
test("pool keeps order", async () => assert.deepEqual(await pool([3, 1, 2], 2, async (x) => { await new Promise((r) => setTimeout(r, x)); return x * 2; }), [6, 2, 4]));
