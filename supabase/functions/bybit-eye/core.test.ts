import test from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { assertReadOnly, call, evaluate, fundingCostPerHour, guard, purses, sign, snapshot, unnamed, watch } from "./core.ts";
const findNew = (o: any, h: any[], b: any[]) => unnamed(o, h, b).fresh;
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
  const two = watch(watch({}, d, 1000).purse, d, 1060);
  assert.match(two.alerts[0].text, /^NOT WATCHING.*10005/);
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
  g = guard(g.purse, [], false); assert.equal(g.alerts.filter((a) => !a.silent).length, 0); assert.ok(g.purse["open:1000"].peak > 10, "a failed read forgets nothing");
  g = guard(g.purse, []); assert.equal(g.alerts.filter((a) => !a.silent).length, 0); g = guard(g.purse, []); assert.match(g.alerts[0].text, /AT short bot has closed. I last saw it at \+8.0%/); assert.deepEqual(g.purse, {});
  assert.equal(guard(two({}, f(105)).purse, [], true, [1003]).alerts.length, 0, "handed over to its Bot ID, not closed");
});

// ---- Never silent, never guessed. Amounts below are made up.
const T = 1798350000;
const opened = (t: number, amt = 100) => ({ description: "fundingAccountRecordTransferToTradingBot", createTime: String(t), txnAmt: String(amt) });
const shut = (t: number, amt = 100) => ({ description: "fundingAccountRecordTransferOutTradingBot", createTime: String(t), txnAmt: String(amt) });
const gbot = (id: string, t: number, equity: number, pct: number, coin = "AAA") => ({ bot_id: id, symbol: `${coin}USDT`, side: "long", closed: false, detail: { equity: String(equity), create_time: String(t * 1000), pnl_per: String(pct / 100) } });
// One minute of the money watch, with the same steps as index.ts.
function desk(start: any = {}) {
  let purse = start, active = new Set<string>(), last: any;
  const at = (now: number, money: number, history: any[], bots: any[] = [], o: any = {}) => {
    const r = o.scan ? { fresh: null, pot: undefined } : unnamed(ov(money), history, bots, purse, now);
    const snap = { bots, fresh: r.fresh, pot: r.pot, scan: o.scan ?? "ok", manual: o.manual ?? null };
    last = watch(purse, snap, now, o.getOut ?? []); purse = last.purse;
    const sent = last.alerts.filter((a: any) => !active.has(a.key) && !a.silent).map((a: any) => a.text);
    active = new Set(last.alerts.map((a: any) => a.key));
    return sent as string[];
  };
  return { at, fresh: (money: number, history: any[], bots: any[] = [], now = T + 9000) => unnamed(ov(money), history, bots, purse, now).fresh, get purse() { return purse; }, get blind() { return last.blind; }, seed(keys: string[]) { active = new Set(keys); } };
}

test("close one bot and open the next a minute later: one bot, watched as normal (BLESS to BTW, 27 Dec)", () => {
  const hist = [opened(T, 270), shut(T + 1500, 275), opened(T + 1560, 283)];
  // BLESS had its Bot ID, BTW did not.
  const d = desk();
  d.at(T + 60, 276, hist.slice(0, 1), [gbot("9", T, 276, 2, "BLESS")]);
  let said = d.at(T + 1500, 0, hist.slice(0, 2), [{ ...gbot("9", T, 275, 2, "BLESS"), closed: true }]);
  for (let m = 0; m < 4; m++) said.push(...d.at(T + 1620 + 60 * m, 280, hist));
  assert.deepEqual(said, [], "nothing about two bots or not watching");
  assert.equal(d.purse[`open:${T + 1560}`].last.toFixed(1), "-1.1");
  // Both without a Bot ID, even when no reading falls between the close and the open.
  for (const gap of [true, false]) {
    const u = desk();
    u.at(T + 60, 272, hist.slice(0, 1)); u.at(T + 120, 272, hist.slice(0, 1));
    const out = gap ? u.at(T + 1500, 0, hist.slice(0, 2)) : [];
    for (let m = 0; m < 3; m++) out.push(...u.at(T + 1620 + 60 * m, 280, hist));
    assert.equal(out.filter((x) => /NOT WATCHING/.test(x)).length, 0);
    assert.match(out.join(), /has closed/);
    assert.equal(u.fresh(280, hist)!.invested, 283);
  }
  // The new one's money is recorded before the old one's money is seen leaving.
  const late = desk(); late.at(T + 60, 272, hist.slice(0, 1));
  late.at(T + 1620, 280, [hist[0], hist[2]]); late.at(T + 1680, 280, hist);
  assert.equal(late.fresh(280, hist)!.invested, 283);
});

test("two bots without a Bot ID: no percent, no false closed, until the ID is pasted", () => {
  const d = desk(), a = [opened(T)], ab = [opened(T), opened(T + 600)];
  d.at(T + 60, 84, a); d.at(T + 120, 84, a);                       // first bot 16% down
  let said: string[] = [];
  for (let m = 0; m < 4; m++) said.push(...d.at(T + 660 + 60 * m, 164, ab));
  assert.equal(said.length, 1);
  assert.match(said[0], /^NOT WATCHING .*More than one.*Last read of the new bot you haven't named yet: 16.0% down.*Check it in Bybit now.*paste the Bot ID/);
  assert.equal(d.fresh(164, ab)!.unsure, "many");
  assert.ok(!said.some((x) => /closed| up /.test(x)));
  assert.equal(d.purse[`open:${T}`].worst.toFixed(0), "-16");
  // One closes. Which one is unknown, so still not watched.
  const one = [...ab, shut(T + 1200)];
  d.at(T + 1260, 82, one);
  assert.equal(d.fresh(82, one)!.unsure, "which");
  // Pasting the other one's ID leaves exactly one candidate... which has gone, so only the ID is watched.
  said = [];
  for (let m = 0; m < 4; m++) said.push(...d.at(T + 1320 + 60 * m, 82, one, [gbot("7", T + 600, 82, -18)]));
  assert.match(said.join(), /no longer see any money in bots without a Bot ID/);
  assert.equal(said.length, 3, "its 18% warning, the old bot has closed, reminders over");
  // With both still open, pasting one ID restores the other.
  const u = desk(); u.at(T + 60, 90, a); u.at(T + 660, 190, ab); u.at(T + 720, 190, ab);
  for (let m = 0; m < 3; m++) u.at(T + 780 + 60 * m, 190, ab, [gbot("7", T + 600, 100, 0)]);
  assert.equal(u.fresh(190, ab, [gbot("7", T + 600, 100, 0)])!.invested, 100);
  assert.equal(u.purse[`open:${T}`].last.toFixed(0), "-10");
});

test("unreadable Bot ID: said once, hourly or every 15 minutes, and nothing repeats on recovery", () => {
  for (const [pct, gap] of [[-16, 900], [-6, 3600]] as const) {
    const d = desk(), h = [opened(T)], good = [gbot("5", T, 100 + pct, pct)], bad = [{ bot_id: "5", symbol: "AAAUSDT", error: "status 10005" }];
    d.at(T + 60, 100 + pct, h, good); d.at(T + 120, 100 + pct, h, good);
    const sent: number[] = [], texts: string[] = [];
    for (let t = T + 180; t <= T + 180 + 7200; t += 60) for (const x of d.at(t, 100 + pct, h, bad)) { sent.push(t); texts.push(x); }
    assert.equal(sent[0], T + 240, "the second bad minute");
    assert.equal(sent[1] - sent[0], gap);
    assert.equal(texts.length, 7200 / gap, "no message about other bots");
    assert.match(texts[0], /^NOT WATCHING your AAA long bot.*status 10005.*\/rmbot 5/);
    assert.equal(/Check it in Bybit now/.test(texts[0]), pct <= -10);
    const back = [...d.at(T + 7500, 100 + pct, h, good), ...d.at(T + 7560, 100 + pct, h, good), ...d.at(T + 7620, 100 + pct, h, good)];
    assert.deepEqual(back, ["Watching your AAA long bot again."]);
  }
});

test("a bot opened while another is unreadable is reported as not watched", () => {
  const d = desk(), bad = [{ bot_id: "123", symbol: "", error: "status 10005" }], h = [opened(T)];
  const said = [...d.at(T + 60, 100, h, bad), ...d.at(T + 120, 100, h, bad)];
  assert.match(said[0], /the bot with ID 123/);
  assert.match(said[1], /NOT WATCHING your bots without a Bot ID.*can't read one of your other bots/);
});

test("a history Bybit won't show, or an amount it doesn't have, is said out loud", () => {
  const d = desk(); d.at(T + 60, 100, [opened(T)]);
  const said = [...d.at(T + 120, 0, [], [], { scan: "HTTP 500" }), ...d.at(T + 180, 0, [], [], { scan: "HTTP 500" })];
  assert.match(said[0], /NOT WATCHING .*money history.*spot new bots/);
  const u = desk(); u.at(T + 60, 100, []);
  assert.match(u.at(T + 120, 100, [])[0], /NOT WATCHING your new bot.*can't tell what you put in/);
});

test("warning levels follow a bot to its pasted Bot ID without being said again", () => {
  const d = desk(), h = [opened(T)];
  d.at(T + 60, 79, h); const first = d.at(T + 120, 79, h);
  assert.match(first[0], /down 21.0%/);
  assert.deepEqual(d.at(T + 180, 79, h, [gbot("7", T, 79, -21)]), []);
  assert.deepEqual(d.at(T + 240, 79, h, [gbot("7", T, 79, -21)]), []);
  assert.equal(d.purse["grid:7"].worst.toFixed(0), "-21");
});

test("Get out stays in the reminder when the money can't be read", () => {
  const d = desk(), h = [opened(T)];
  d.at(T + 60, 84, h); d.at(T + 120, 84, h);
  const o = { getOut: [`bot:open:${T}`] };
  d.at(T + 180, 0, [], [], { ...o, scan: "HTTP 500" });
  const said = d.at(T + 240, 0, [], [], { ...o, scan: "HTTP 500" });
  assert.match(said[0], /I had said Get out.*still stands/);
  assert.deepEqual(d.blind.map((b: any) => b.trade), [`bot:open:${T}`]);
});

test("going live with a bot open keeps its levels and best profit and says nothing again", () => {
  // The shape the version live on 27 Dec saves: no _pot, no times. Figures are made up.
  const id = `open:${T + 1560}`;
  const saved = { [id]: { gave: true, last: 4.4, name: "Your BTW short bot", peak: 9.5, worst: -12.3 } };
  const d = desk(structuredClone(saved));
  d.seed([`gave:${id}`, `loss:${id}:10`]);
  const hist = [opened(T + 1560, 100), shut(T + 1500), opened(T), shut(T - 500), opened(T - 900), opened(T - 3000)];
  const manual = { symbol: "BTWUSDT", side: "short" };
  for (let m = 0; m < 5; m++) assert.deepEqual(d.at(T + 9000 + 60 * m, 104.4, hist, [], { manual }), []);
  const p = d.purse[id];
  assert.deepEqual([p.peak, p.worst, p.gave, p.gaves, p.name], [9.5, -12.3, 9.5, 1, "Your BTW short bot"]);
});

test("removing a wrong Bot ID never claims to be watching it again", () => {
  const d = desk(), bad = [{ bot_id: "123", symbol: "", error: "status 10005" }];
  d.at(T + 60, 0, [], bad); assert.equal(d.at(T + 120, 0, [], bad).length, 1);
  assert.deepEqual([...d.at(T + 180, 0, []), ...d.at(T + 240, 0, []), ...d.at(T + 300, 0, [])], []);
});

test("an update that lands while the money history is failing still starts from the watched bot", () => {
  const id = `open:${T}`, d = desk({ [id]: { last: 0, peak: 0, worst: 0, name: "Your AAA long bot" } });
  d.at(T + 60, 0, [], [], { scan: "HTTP 500" });
  assert.equal(d.fresh(100, [opened(T), opened(T - 900), opened(T - 3000)])!.invested, 100);
});

// ── best profit warnings and the Trailing Stop ────────────────────────────────
const bots = (pct: number, extra: any = {}) => [{ id: "open:1", name: "Your BTW short bot", pct, ...extra }];
// Each figure is read for two minutes. Returns what was newly said.
function run(pcts: number[], extra: any = {}, start: any = {}) {
  let purse = start; const seen = new Set<string>(), said: { key: string; text: string }[] = [];
  for (const p of pcts) for (let k = 0; k < 2; k++) {
    const g = guard(purse, bots(p, extra)); purse = g.purse;
    for (const a of g.alerts) { if (!seen.has(a.key) && !a.silent) said.push(a); seen.add(a.key); }
  }
  return { said, purse, keys: said.map((a) => a.key) };
}
const only = (r: ReturnType<typeof run>, k: string) => r.said.filter((a) => a.key.split(":")[0] === k);

test("half the profit given back is said again after a clearly higher best", () => {
  const g = only(run([8, 3, 17.7, 8.3]), "gave");
  assert.deepEqual(g.map((a) => a.key), ["gave:open:1", "gave:open:1:2"]);
  assert.match(g[1].text, /given back half its profit again: best so far 17.7%, now 8.3%/);
});
test("not again for a slightly higher best, or while it hovers", () => {
  assert.equal(only(run([8, 3, 4.5, 3, 4.5, 2]), "gave").length, 1);
  assert.equal(only(run([8, 3, 12.9, 4]), "gave").length, 1, "4.9 points higher is not enough");
  assert.equal(only(run([8, 3, 13, 4]), "gave").length, 2, "5 points higher is");
});
test("was up and now losing works the same way", () => {
  const f = only(run([8, -1, 2, -1, 14, -2]), "flip");
  assert.deepEqual(f.map((a) => a.key), ["flip:open:1", "flip:open:1:2"]);
});
test("a bot warned before the update stays quiet, then warns on a higher best", () => {
  const old = { "open:1": { peak: 9.5, worst: 0, last: 4, name: "Your BTW short bot", gave: true } };
  assert.deepEqual(run([4, 3], {}, old).keys.filter((k) => k !== "gave:open:1"), []);
  // "gave:open:1" is the key the live version already sent, so it is in active_alerts and stays quiet.
  assert.deepEqual(only(run([4, 16, 7], {}, old), "gave").map((a) => a.key), ["gave:open:1", "gave:open:1:2"]);
});
test("Trailing Stop is suggested once, at 12% up, with 7%", () => {
  assert.equal(only(run([11.9]), "trail").length, 0);
  const t = only(run([12.4, 20, 13, 30]), "trail");
  assert.equal(t.length, 1);
  assert.match(t[0].text, /All Trading Bots, tap Trailing Stop under the bot and set 7%/);
  assert.match(t[0].text, /Switch it on early, it does not remember an earlier high/);
  assert.match(t[0].text, /close at about \+4.5%.*guess from very few trades.*can't see it without a Bot ID/);
});
test("no Trailing Stop message on one odd reading, or once it has slid under 9%", () => {
  let g = guard({}, bots(5)); g = guard(g.purse, bots(14)); assert.ok(!g.alerts.some((a) => a.key.startsWith("trail")));
  const was = { "open:1": { peak: 13, worst: 0, last: 8.9, name: "x" } };
  assert.equal(only(run([8.9], {}, was), "trail").length, 0);
  assert.equal(only(run([9], {}, { "open:1": { ...was["open:1"], last: 9 } }), "trail").length, 1);
});
test("with a Trailing Stop already on, it is confirmed once and not suggested", () => {
  const r = run([13, 16], { trail: 5, trailAt: 9.0 });
  assert.equal(only(r, "trail").length, 0);
  assert.equal(only(r, "trailon").length, 1);
  assert.match(only(r, "trailon")[0].text, /5% Trailing Stop on your BTW short bot. It would close the bot at about \+9.0% now/);
});
test("Bybit's exit level becomes a percentage, and pasting a Bot ID repeats nothing", () => {
  const raw = (o: any) => [{ bot_id: "7", symbol: "FIGHTUSDT", side: "short", detail: { pnl_per: "0.1449835", equity: "407.93", create_time: "1798400569870", ...o } }];
  const on = purses(raw({ trailing_stop_per: "0.05", trailing_stop_exit_equity: "388.23" }), null, null)[0];
  assert.equal(on.trail, 5); assert.ok(Math.abs(on.trailAt! - 9.0) < 0.05, String(on.trailAt));
  assert.equal(purses(raw({ trailing_stop_per: "0" }), null, null)[0].trail, undefined);
  const before = run([16, 7]), named = [{ id: "grid:7", name: "Your BTW short bot", pct: 7, opened: 1 }];
  const g = guard({ "open:1": before.purse["open:1"] }, named);
  assert.deepEqual(g.alerts.filter((a) => !a.silent), []);
});

