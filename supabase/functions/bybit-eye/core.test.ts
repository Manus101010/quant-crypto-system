import test from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { assertReadOnly, call, evaluate, findNew, fundingCostPerHour, guard, purses, sign, snapshot } from "./core.ts";
const never = (async () => { throw new Error("network used"); }) as any;
test("signature matches HMAC SHA256", async () => assert.equal(await sign("s", "abc"), createHmac("sha256", "s").update("abc").digest("hex")));
test("trading and transfer paths are refused before any request", async () => {
  for (const p of ["/v5/order/create", "/v5/fgridbot/close", "/v5/fgridbot/create", "/v5/asset/withdraw/create"])
    for (const m of ["GET", "POST"] as const) await assert.rejects(call(m, p, {}, "k", "s", never), /refused/);
});
test("only an explicit read only key passes", () => {
  assert.doesNotThrow(() => assertReadOnly({ readOnly: 1 }));
  for (const x of [{ readOnly: 0 }, {}, null]) assert.throws(() => assertReadOnly(x as any));
});
test("funding direction", () => {
  assert.ok(Math.abs(fundingCostPerHour("short", -0.003, 1) - 0.3) < 1e-9);
  assert.ok(fundingCostPerHour("long", -0.003, 1) < 0);
});
const now = new Date("2026-12-24T16:00:00Z");
const bot = { bot_id: "1", symbol: "DIAUSDT", side: "short", mark: 0.17, liq: 0.3, price_above: 0.1745, price_below: 0.145, max_hours: 3, max_funding_pct_hr: 0.3, funding_cost_pct_hr: 0.1, first_seen: "2026-12-24T15:00:00Z" };
test("alerts fire only when due", () => {
  assert.equal(evaluate([bot], now).length, 0);
  const k = evaluate([{ ...bot, mark: 0.175, liq: 0.18, funding_cost_pct_hr: 0.31, first_seen: "2026-12-24T12:00:00Z" }], now).map((a) => a.key.split(":")[0]);
  assert.deepEqual(k, ["above", "fund", "time", "liq"]);
});
const fake = (ro: number, gridCode = 0) => (async (u: string) => {
  const p = new URL(u).pathname;
  const result: any = p.endsWith("query-api") ? { readOnly: ro } : p.endsWith("detail") ? { detail: { grid_mode: "FUTURE_GRID_MODE_SHORT", mark_price: "0.17", liquidation_price: "0.3" } }
    : p.endsWith("tickers") ? { list: [{ fundingRate: "-0.004", fundingIntervalHour: "1" }] } : { list: [] };
  return Response.json({ retCode: p.endsWith("detail") ? gridCode : 0, retMsg: "denied", result });
}) as any;
test("snapshot reads bots, and a refused bot becomes an alert", async () => {
  const s = await snapshot([bot], "k", "s", fake(1));
  assert.ok(Math.abs(s.bots[0].funding_cost_pct_hr - 0.4) < 1e-9);
  const d = await snapshot([bot], "k", "s", fake(1, 10005));
  assert.match(evaluate(d.bots, now)[0].text, /10005/);
  await assert.rejects(snapshot([bot], "k", "s", fake(0)), /not Read-Only/);
});
test("a closed bot gives one closed alert and no others", async () => {
  const f = (async (u: string) => { const p = new URL(u).pathname; return Response.json({ retCode: 0, result: p.endsWith("query-api") ? { readOnly: 1 } : p.endsWith("detail") ? { detail: { symbol: "DIAUSDT", grid_mode: "FUTURE_GRID_MODE_SHORT", status: "FUTURE_GRID_STATUS_COMPLETED" } } : { list: [] } }); }) as any;
  const s = await snapshot([{ ...bot, symbol: "" }], "k", "s", f);
  const a = evaluate(s.bots, now);
  assert.deepEqual(a.map((x) => x.key), ["closed:1"]);
  assert.match(a[0].text, /DIAUSDT short/);
});
test("open time comes from Bybit when known", () => {
  const k = evaluate([{ ...bot, opened_ms: now.getTime() - 4 * 3.6e6 }], now).map((a) => a.key);
  assert.deepEqual(k, ["time:1"]);
});
const ov = (eq: number) => ({ list: [{ accountType: "TradingBot", categories: [{ category: "Futures Grid Bot", coinDetail: [{ coin: "USDT", equity: String(eq) }] }] }] });
const hist = [{ description: "fundingAccountRecordTransferToTradingBot", createTime: "1798208927", txnAmt: "438.7898" }, { description: "fundingAccountRecordTransferOutTradingBot", createTime: "1798208736", txnAmt: "438.7" }, { description: "fundingAccountRecordTransferToTradingBot", createTime: "1798193033", txnAmt: "329.8497" }];
const running = (eq: number, ms: number) => ({ closed: false, detail: { equity: String(eq), create_time: String(ms) } });
test("a new bot is spotted from the money, a known one is not", () => {
  const n = findNew(ov(437.42), hist, [])!; assert.equal(n.id, "open:1798208927"); assert.equal(n.invested, 438.7898); assert.equal(n.equity, 437.42);
  assert.equal(findNew(ov(437.42), hist, [running(436.9, 1798208927100)]), null);
  assert.equal(findNew(ov(0), hist, []), null);
});
test("a second bot is spotted next to a watched one", () => {
  const n = findNew(ov(700), hist, [running(320, 1798193033043)])!; assert.equal(n.id, "open:1798208927"); assert.ok(Math.abs(n.equity - 380) < 1e-9);
});
test("no guess while a watched bot can't be read", () => assert.equal(findNew(ov(437), hist, [{ error: "x" }]), null));
test("asks for the coin, reminds once, and warns before the key runs out", () => {
  const fresh = { id: "open:1", invested: 438.79, equity: 437, opened: now.getTime() / 1000 - 60 };
  assert.deepEqual(evaluate([], now, { fresh, key_days_left: 89 }).map((a) => a.key), ["new:open:1"]);
  assert.equal(evaluate([], now, { fresh: { ...fresh, opened: fresh.opened - 1000 } }).length, 2);
  assert.deepEqual(evaluate([], now, { key_days_left: 14 }).map((a) => a.key), ["apikey:14"]);
});

test("money guard: an unnamed bot is watched from its first minute", () => {
  const f = (eq: number) => purses([], { id: "open:1", invested: 100, equity: eq }, null);
  const two = (p: any, x: any) => guard(guard(p, x).purse, x);
  assert.equal(guard({}, f(60)).alerts.length, 0, "one odd reading is ignored");
  let g = two({}, f(99)); assert.equal(g.alerts.length, 0);
  g = two(g.purse, f(108)); assert.equal(g.alerts.length, 0);
  g = two(g.purse, f(103)); assert.deepEqual(g.alerts.map((a) => a.key), ["gave:open:1"]);
  g = two(g.purse, f(97)); assert.match(g.alerts.find((a) => a.key.startsWith("flip"))!.text, /was up 8.0% and is now losing/);
  g = two(g.purse, f(88)); assert.match(g.alerts.find((a) => a.key === "loss:open:1:10")!.text, /haven't named yet is down 12.0%/);
  g = two(g.purse, f(73)); const loud = g.alerts.filter((a) => a.key.startsWith("loss") && !a.silent); assert.equal(loud.length, 1); assert.match(loud[0].text, /^GET OUT.*down 27.0%.*25% limit/);
  g = two(g.purse, f(90)); assert.ok(g.alerts.some((a) => a.key === "loss:open:1:25"), "stays marked, so hovering never repeats it");
  assert.equal(guard(g.purse, []).purse["open:1"].gone, 1);
  assert.equal(purses([], { id: "x", invested: null, equity: 5 }, null).length, 0);
  assert.match(purses([], { id: "x", invested: 10, equity: 5 }, { symbol: "ATUSDT", side: "long" })[0].name, /Your AT long bot/);
});

test("money guard: said once, survives a failed read, and says when a bot closes", () => {
  const f = (eq: number) => purses([], { id: "open:1000", invested: 100, equity: eq }, { symbol: "ATUSDT", side: "short" }), two = (p: any, x: any) => guard(guard(p, x).purse, x);
  let g = two({}, f(111)); g = two(g.purse, f(105)); g = two(g.purse, f(108));
  assert.ok(g.alerts.some((a) => a.key.startsWith("gave")), "stays marked while it hovers, so it is not sent twice");
  g = guard(g.purse, [], false); assert.equal(g.alerts.length, 0); assert.ok(g.purse["open:1000"].peak > 10, "a failed read forgets nothing");
  g = guard(g.purse, []); assert.equal(g.alerts.length, 0); g = guard(g.purse, []); assert.match(g.alerts[0].text, /AT short bot has closed. I last saw it at \+8.0%/); assert.deepEqual(g.purse, {});
  assert.equal(guard(two({}, f(105)).purse, [], true, [1003]).alerts.length, 0, "handed over to its Bot ID, not closed");
});
