import test from "node:test";
import assert from "node:assert/strict";
import { analyse, type Bar, board, bouncing, broke, closed, decide, exits, gridOf, span, temper, clusters, type Input, type Market, say, step, structure } from "./core.ts";
const NOW = 1_800_000_000;
let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647 - 0.5);
// path(i) gives the close of 5m bar i (0..N-1); higher timeframes are built from it.
const N = 200 * 48;
function make(path: (i: number) => number, noise = 0.0008): Market {
  const m: Bar[] = []; let p = path(0);
  for (let i = 0; i < N; i++) { const c = path(i) * (1 + noise * rnd()); m.push({ t: NOW - (N - i) * 300, o: p, c, h: Math.max(p, c) * 1.0006, l: Math.min(p, c) * 0.9994, v: 100 + 20 * rnd() }); p = c; }
  const up = (n: number) => { const r: Bar[] = []; for (let i = 0; i + n <= N; i += n) { const g = m.slice(i, i + n); r.push({ t: g[0].t, o: g[0].o, c: g[n - 1].c, h: Math.max(...g.map((x) => x.h)), l: Math.min(...g.map((x) => x.l)), v: g.reduce((a, x) => a + x.v, 0) }); } return r.slice(-200); };
  return { m5: m.slice(-200), m15: up(3), h1: up(12), h4: up(48) };
}
const flat = make(() => 50000);
const rise = (i: number) => 0.04 * Math.exp((i / N) * 0.5) * (1 + 0.006 * Math.sin(i / 9));
const roll = (i: number) => rise(Math.min(i, N - 70)) * (i > N - 70 ? 1 - 0.0011 * (i - N + 70) + 0.006 * Math.sin((i - N + 70) / 5) : 1);
const input = (coin: Market, side: "long" | "short", o: Partial<Input> = {}): Input => ({ trade: { id: "x", symbol: "CATIUSDT", side, mark: coin.m5.at(-1)!.c, pnl: 40, pnlPct: 12, entry: 0.05, liq: 0.03, notional: 900, equity: 370, opened: NOW - 7200 }, coin, btc: flat, oi: [], btcOi: [], longShare: [], taker: null, peakPnl: 40, now: NOW, ...o });
const mirror = (m: Market): Market => Object.fromEntries(Object.entries(m).map(([k, b]) => [k, b.map((x) => ({ ...x, o: 1 / x.o, c: 1 / x.c, h: 1 / x.l, l: 1 / x.h }))])) as Market;

test("a clean uptrend is healthy for a long", () => { const a = analyse(input(make(rise), "long")); assert.equal(a.raw, "HEALTHY", JSON.stringify(a.votes)); });
test("a rolled over chart is flagged", () => { const a = analyse(input(make(roll), "long", { trade: { ...input(flat, "long").trade, pnl: 20, mark: 0.06 } })); assert.notEqual(a.raw, "HEALTHY", JSON.stringify(a.votes)); assert.ok(a.votes.trend === 2); });
test("shorts are the exact mirror of longs", () => {
  const up = make(rise, 0), a = analyse(input(up, "long")), b = analyse(input(mirror(up), "short"));
  for (const k of ["structure", "trend", "higher", "candles", "volume"]) assert.equal(a.votes[k], b.votes[k], k);
});
test("a steady climb is good for a long and bad for a short", () => {
  const m = make((i) => 0.04 * Math.exp((i / N) * 6)), l = analyse(input(m, "long")), s = analyse(input(m, "short"));
  assert.equal(l.raw, "HEALTHY"); assert.ok(s.score >= 4, JSON.stringify(s.votes));
});
test("only closed candles count", () => { const b = [{ t: 0, o: 1, h: 1, l: 1, c: 1, v: 1 }, { t: 300, o: 1, h: 9, l: 1, c: 9, v: 1 }]; assert.equal(closed(b, 5, 599).length, 1); assert.equal(closed(b, 5, 600).length, 2); });
test("lower high plus a lost low is a break", () => {
  const p = [10, 11, 12, 11, 10, 11, 11.6, 11, 10.5, 9.4], b = p.map((c, i) => ({ t: i, o: c, c, h: c + 0.1, l: c - 0.1, v: 1 }));
  assert.equal(structure(b).broken, true); assert.equal(structure(b.slice(0, 9)).broken, false);
});
test("giving back profit counts, small wiggles don't", () => {
  const c = make(rise), t = input(c, "long").trade;
  assert.equal(analyse(input(c, "long", { trade: { ...t, pnl: 20 }, peakPnl: 40 })).votes.grid, 2);
  assert.equal(analyse(input(c, "long", { trade: { ...t, pnl: 2 }, peakPnl: 5 })).votes.grid, 0);
});
test("escalates on two reads, relaxes on three", () => {
  let m: any = { state: "HEALTHY", pending: null, pending_n: 0, calm_n: 0 };
  m = step(m, "WATCH", 4); assert.equal(m.changed, false); m = step(m, "ROLLING OVER", 7); assert.equal(m.state, "ROLLING OVER"); assert.ok(m.changed);
  m = step(m, "HEALTHY", 2); m = step(m, "ROLLING OVER", 7); m = step(m, "HEALTHY", 2); m = step(m, "HEALTHY", 1); assert.equal(m.state, "ROLLING OVER");
  m = step(m, "HEALTHY", 1); assert.equal(m.state, "HEALTHY");
});
test("a coin that follows Bitcoin is recognised, and a Bitcoin drop hurts it", () => {
  const w = Array.from({ length: N }, () => rnd()); let s = 0; const c = w.map((x) => (s += x * 0.004)); const b = (i: number) => 50000 * Math.exp(c[i] + (i >= N - 3 ? -0.012 * (i - N + 4) / 3 : 0));
  const btc = make(b, 0), coin = make((i) => 0.05 * (b(i) / 50000) ** 1.5, 0), a = analyse(input(coin, "long", { btc }));
  assert.ok(Math.abs(a.facts.btc.beta - 1.5) < 0.2, String(a.facts.btc.beta)); assert.ok(a.facts.btc.shock && a.votes.bitcoin === 2, JSON.stringify(a.facts.btc)); assert.equal(analyse(input(coin, "short", { btc })).votes.bitcoin, 0);
});
test("clusters: longs below, shorts above, swept levels removed", () => {
  const b = Array.from({ length: 30 }, (_, i) => ({ t: i * 300, o: 100, c: 100, h: 100.1, l: 99.9, v: 1 })), oi = b.map((x, i) => ({ t: x.t, v: 1000 + (i === 5 ? 500 : i > 5 ? 500 : 0) }));
  const k = clusters(b, oi, 100)!; assert.ok(k.below!.price < 100 && k.above!.price > 100);
  b[20].l = 90; const s = clusters(b, oi, 100)!; assert.equal(s.below, null);
});
test("the message is plain, complete and has no dashes", () => {
  for (const s of ["long", "short"] as const) { const a = analyse(input(make(rise), s, { taker: { buy: 5, sell: 3, mins: 4 } })), t = say("WATCH", a.facts, "test"); assert.ok(!/NaN|undefined|null|Infinity|[–—]| - /.test(t), t); assert.match(t, /change my mind|Turn confirmed/); }
});
test("a late entry into an overheated coin is marked down, but isn't called a turn", () => {
  const m = make((i) => 0.04 * (1 + (i > N - 60 ? 0.012 * (i - N + 60) : 0))); m.m15.at(-1)!.v = 9000;
  const t = { ...input(m, "long").trade, entry: m.m5.at(-1)!.c * 1.01, pnl: -18, opened: NOW - 1200 }, a = analyse(input(m, "long", { trade: t, peakPnl: 0 }));
  assert.ok(a.facts.stretch.late && a.votes.stretched >= 3, JSON.stringify([a.votes, a.facts.stretch])); assert.notEqual(a.raw, "ROLLING OVER");
  assert.match(say("WATCH", a.facts, "x"), /Late entry/);
});
test("a bot known only by its coin still gets a full message", () => {
  const m = make(rise), t = { ...input(m, "long").trade, entry: null, liq: 0, notional: 0 }, a = analyse(input(m, "long", { trade: t }));
  assert.ok(!/NaN|undefined|null|Infinity/.test(say("HEALTHY", a.facts, ""))); assert.ok(!/NaN|undefined/.test(board(a.votes)));
});
test("a 15m close past the level he was given is called out, for both sides", () => {
  assert.ok(broke(0.05999, "short", 0.0626)); assert.ok(!broke(0.05999, "short", 0.0599)); assert.ok(broke(0.05, "long", 0.049)); assert.ok(!broke(null, "long", 1)); assert.ok(!broke(0.05, "long", 0.051));
  const a = analyse(input(make(rise), "short")), t = say("WATCH", { ...a.facts, levelBroken: 0.05999 }, "my level broke");
  assert.match(t, /The level I gave you is broken: a 15m candle closed above 0.05999/); assert.ok(!/change my mind/.test(t));
});

test("last night's AT long is called what it was", () => {
  const f = { pnlPct: -32.84, hours: 5.1 }, why = exits("WATCH", f, 0);
  assert.equal(temper("HEALTHY", f.pnlPct, why), "GET OUT"); assert.match(why[0], /32.8%, past your own 25% limit/); assert.match(why[1], /5h 6m/);
  assert.equal(temper("HEALTHY", -12, exits("HEALTHY", { pnlPct: -12, hours: 1 }, 0)), "WATCH"); assert.equal(temper("HEALTHY", 8, []), "HEALTHY");
  assert.deepEqual(exits("WATCH", { pnlPct: -10, hours: 1 }, 2), ["2 of the levels I gave you have broken"]); assert.deepEqual(exits("WATCH", { pnlPct: -9.9, hours: 1 }, 2), []); assert.deepEqual(exits("ROLLING OVER", { pnlPct: 4, hours: 9 }, 5), []);
  const m = step({ state: "WATCH", pending: null, pending_n: 0, calm_n: 0 }, "GET OUT", 4); assert.equal(m.state, "GET OUT"); assert.ok(m.changed);
  const a = analyse(input(make(rise), "short")), t = say("GET OUT", { ...a.facts, exitReasons: why }, "first look"); assert.match(t, /My view: close it/); assert.ok(!/[–—]|undefined|NaN/.test(t)); assert.equal(span(0.5), "30m");
});

test("the bot's own setup is shown, and a missing stop is called out", () => {
  const a = analyse(input(make(rise), "short", { trade: { ...input(flat, "short").trade, grid: { low: 0.045, high: 0.056, profit: 1, open: 1, fills: 9, cells: 88, lev: 7 } } })), t = say("WATCH", a.facts, "");
  assert.match(t, /Grid 0.045 to 0.056, 88 grids, 7x. NO STOP LOSS SET/); assert.ok(!/undefined|NaN/.test(t));
});

test("a chart based Get out needs a second read and is taken back when its reason goes", () => {
  const f = { pnlPct: -23.07, hours: 2.1 };
  assert.deepEqual(exits("ROLLING OVER", f, 0, false), []); assert.equal(exits("ROLLING OVER", f, 0, true).length, 1);
  assert.equal(exits("WATCH", { pnlPct: -26, hours: 1 }, 0, false).length, 1, "his loss limit never waits");
  assert.ok(bouncing("short", 0.0510, 0.05155)); assert.ok(!bouncing("short", 0.05154, 0.05155)); assert.ok(bouncing("long", 1.01, 1)); assert.ok(!bouncing("long", 0.99, 1));
  let m: any = { state: "GET OUT", pending: null, pending_n: 0, calm_n: 0 }; m = step(m, "WATCH", 5); assert.equal(m.state, "GET OUT"); m = step(m, "WATCH", 5); assert.equal(m.state, "WATCH"); assert.ok(m.changed);
});

test("a Get out is kept and marked old when the money is lost, never turned healthy", async () => {
  const { holdOld, OLD } = await import("./core.ts");
  const said = "AAAUSDT short: GET OUT\nMy view: close it";
  assert.equal(holdOld(said), OLD + said);
  assert.equal(holdOld(holdOld(said)), OLD + said, "marked once");
});

test("two broken levels is Rolling over from 5% down and Get out from 10%", () => {
  const read = (mem: any, pct: number, o: any = {}) => decide(mem, o.raw ?? "WATCH", { pnlPct: pct, hours: 1 }, o.pnl ?? pct, o.lost ?? true, o.bounce ?? false);
  const one = { state: "WATCH", breaks: 1 };
  assert.equal(read(one, -4.9).verdict, "WATCH");
  const warn = read(one, -5.3); assert.equal(warn.verdict, "ROLLING OVER"); assert.deepEqual(warn.reasons, []); assert.ok(warn.seen);
  assert.equal(read(one, -5.3, { bounce: true }).verdict, "WATCH");
  assert.equal(read({ ...one, exit_seen: true }, -9.9).verdict, "ROLLING OVER");
  const out = read({ state: "ROLLING OVER", breaks: 2, exit_seen: true }, -10, { lost: false });
  assert.equal(out.verdict, "GET OUT", "no extra wait once it passes 10%"); assert.match(out.reasons[0], /2 of the levels/);
  assert.equal(read(one, -5.3, { pnl: 1 }).breaks, 0);
  const m = step({ state: "WATCH", pending: null, pending_n: 0, calm_n: 0 }, "ROLLING OVER", 7); assert.equal(m.state, "WATCH", "two reads in a row");
});
test("the 25% limit is exactly as it was", () => {
  assert.equal(decide({ state: "WATCH" }, "HEALTHY", { pnlPct: -25, hours: 1 }, -25, false, true).verdict, "GET OUT");
  assert.equal(decide({ state: "WATCH" }, "HEALTHY", { pnlPct: -24.9, hours: 1 }, -24.9, false, false).verdict, "WATCH");
});
test("a Get out already given still holds while 5% down", () => {
  const d = decide({ state: "GET OUT", breaks: 3, exit_seen: true }, "WATCH", { pnlPct: -6, hours: 1 }, -6, false, false);
  assert.equal(d.verdict, "GET OUT"); assert.match(d.reasons.at(-1)!, /nothing has cleared/);
});

test("a % stop and a Trailing Stop are never called no stop", () => {
  const bot = { min_price: "0.016", max_price: "0.022", equity: "407.93", pnl_per: "0.1449835", cell_number: "20", leverage: "5" };
  const text = (o: any) => { const a = analyse(input(make(rise), "short", { trade: { ...input(flat, "short").trade, grid: gridOf({ ...bot, ...o }) } })); return say("WATCH", a.facts, ""); };
  assert.match(text({}), /NO STOP LOSS SET/);
  const trail = text({ trailing_stop_per: "0.05", trailing_stop_exit_equity: "388.23" });
  assert.match(trail, /Trailing Stop 5%, closes at about \+9.0%/); assert.ok(!/NO STOP/.test(trail));
  assert.ok(!/NO STOP/.test(text({ trailing_stop_per: "0.05" })));
  const pct = text({ stop_loss_per: "0.2" }); assert.match(pct, /Stop Loss 20%/); assert.ok(!/NO STOP|[–—]|undefined|NaN/.test(pct));
  assert.match(text({ stop_loss_price: "0.0225" }), /Stop 0.0225/);
});

