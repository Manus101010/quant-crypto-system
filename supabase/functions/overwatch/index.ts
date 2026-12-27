// Every 5 minutes (pg_cron): read each open trade, vote, log, and queue a message when due.
// Uses only Bybit's public market data plus the snapshot bybit-eye already saved.
import { analyse, board, bouncing, broke, exits, temper, holdOld, type Bar, closed, type Input, type Market, type Mem, say, step, type Trade } from "./core.ts";
const env = (k: string) => Deno.env.get(k) ?? "";
type Dict = Record<string, any>;
const key = env("SUPABASE_SERVICE_ROLE_KEY"), H = { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json" };
async function db(path: string, method = "GET", body?: unknown, prefer = "return=minimal") {
  const r = await fetch(`${env("SUPABASE_URL")}/rest/v1/${path}`, { method, headers: { ...H, Prefer: prefer }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!r.ok) throw new Error(`database HTTP ${r.status} on ${path.split("?")[0]}`);
  return method === "GET" ? await r.json() : null;
}
// Supabase shares its addresses with other people, so Bybit sometimes says "too many visits":
// wait a little longer each time and switch between Bybit's two public addresses.
async function pub(path: string, q: Dict, tries = 4): Promise<any[]> {
  try {
    const r = await fetch(`https://${tries % 2 ? "api.bytick.com" : "api.bybit.com"}/v5/market/${path}?${new URLSearchParams({ category: "linear", ...q })}`, { signal: AbortSignal.timeout(8000) });
    const d = await r.json(); if (d.retCode !== 0) throw new Error(`${path} ${d.retCode}: ${d.retMsg}`); return d.result.list;
  } catch (e) { if (tries <= 1) throw e; await new Promise((k) => setTimeout(k, (5 - tries) * 1200 + Math.random() * 600)); return pub(path, q, tries - 1); }
}
const bars = async (symbol: string, mins: number, now: number): Promise<Bar[]> => closed((await pub("kline", { symbol, interval: String(mins), limit: "200" })).map((k) => ({ t: +k[0] / 1000, o: +k[1], h: +k[2], l: +k[3], c: +k[4], v: +k[6] })), mins, now);
const market = async (s: string, now: number): Promise<Market> => { const [m5, m15, h1, h4] = await Promise.all([5, 15, 60, 240].map((m) => bars(s, m, now))); return { m5, m15, h1, h4 }; };
const series = async (path: string, q: Dict, f: (x: any) => number) => (await pub(path, q)).map((x) => ({ t: +x.timestamp / 1000, v: f(x) })).sort((a, b) => a.t - b.t);
const oi = (symbol: string) => series("open-interest", { symbol, intervalTime: "5min", limit: "200" }, (x) => +x.openInterest);

export function trades(snap: Dict): Trade[] {
  const out: Trade[] = [];
  for (const b of snap?.bots ?? []) if (!b.closed && !b.error && b.mark > 0) {
    const g = b.detail; out.push({ id: `grid:${b.bot_id}`, symbol: b.symbol, side: b.side, mark: b.mark, pnl: +g.pnl, pnlPct: 100 * +g.pnl_per, entry: +g.entry_price, liq: b.liq, notional: Math.abs(+g.current_position) * b.mark, equity: +g.equity, opened: +g.create_time / 1000,
      grid: { low: +g.min_price, high: +g.max_price, profit: +g.grid_profit, open: +g.unrealised_pnl, fills: +g.arbitrage_num, cells: +g.cell_number || undefined, lev: +g.leverage || undefined, stop: +g.stop_loss_price || undefined, tp: +g.take_profit_price || undefined } });
  }
  for (const p of snap?.positions ?? []) {
    const im = +p.positionIM || +p.positionValue / (+p.leverage || 1), pnl = +p.unrealisedPnl;
    out.push({ id: `pos:${p.symbol}:${p.side}:${p.createdTime}`, symbol: p.symbol, side: p.side === "Sell" ? "short" : "long", mark: +p.markPrice, pnl, pnlPct: (100 * pnl) / im, entry: +p.avgPrice, liq: +p.liqPrice || 0, notional: +p.positionValue, equity: im + pnl, opened: +p.createdTime / 1000 });
  }
  // A bot he named by coin only: no Bot ID needed, P&L comes from the money in it.
  const n = snap?.fresh, m = snap?.manual;
  if (n && m && n.invested && !n.unsure) out.push({ id: `bot:${n.id}`, symbol: m.symbol, side: m.side, mark: 0, pnl: n.equity - n.invested, pnlPct: 100 * (n.equity / n.invested - 1), entry: null, liq: 0, notional: 0, equity: n.equity, opened: n.opened ?? Date.parse(m.created_at) / 1000 });
  return out;
}
async function grade(now: number) {
  // Mark each call against what price did 1 and 3 hours later (signed: plus = good for the trade).
  const rows: Dict[] = await db(`overwatch_log?ret_3h=is.null&at=lt.${new Date((now - 3600) * 1000).toISOString()}&at=gt.${new Date((now - 43200) * 1000).toISOString()}&select=id,at,symbol,side,price,ret_1h&order=id&limit=40`);
  for (const s of [...new Set(rows.map((r) => r.symbol))].slice(0, 2)) {
    const b = await bars(s, 5, now);
    await Promise.all(rows.filter((r) => r.symbol === s).map((r) => {
      const t = Date.parse(r.at) / 1000, at = (h: number) => { const x = b.find((y) => y.t + 300 >= t + h * 3600); return x ? (r.side === "long" ? 1 : -1) * 100 * (x.c / r.price - 1) : null; };
      const a = r.ret_1h ?? at(1), c = at(3); return a == null && c == null ? null : db(`overwatch_log?id=eq.${r.id}`, "PATCH", { ret_1h: a, ret_3h: c });
    }));
  }
}

Deno.serve(async (req) => {
  const ok = await fetch(`${env("SUPABASE_URL")}/rest/v1/rpc/bybit_eye_check`, { method: "POST", headers: H, body: JSON.stringify({ given: req.headers.get("x-watch-secret") ?? "" }) });
  if (!ok.ok || (await ok.json()) !== true) return new Response("no", { status: 401 });
  const now = Date.now() / 1000, done: Dict[] = [];
  try {
    const [[acct], [cfg]] = await Promise.all([db("bybit_state?id=eq.1&select=snapshot,updated_at,error"), db("overwatch_config?id=eq.1")]);
    if (acct?.snapshot?.fresh) acct.snapshot.manual = (await db(`overwatch_manual?open_id=eq.${encodeURIComponent(acct.snapshot.fresh.id)}`))[0] ?? null;   // named a second ago counts
    const fresh = acct && !acct.error && now - Date.parse(acct.updated_at) / 1000 < 600, open = fresh ? trades(acct.snapshot) : [];
    // Trades we know are open but can't value: keep what was last said.
    const lost: string[] = fresh ? (acct.snapshot.blind ?? []).map((b: Dict) => b.trade) : trades(acct?.snapshot).map((t) => t.id);
    for (const id of lost.filter((id) => !open.some((t) => t.id === id))) {
      const [row] = await db(`overwatch_state?trade_id=eq.${encodeURIComponent(id)}&select=last_text`);
      if (row?.last_text) await db(`overwatch_state?trade_id=eq.${encodeURIComponent(id)}`, "PATCH", { last_text: holdOld(row.last_text), updated_at: new Date(now * 1000).toISOString() });
    }
    if (open.length) {
      const [btc, btcOi] = await Promise.all([market("BTCUSDT", now), oi("BTCUSDT")]);
      for (const t of open.slice(0, 5)) try {
        let [coin, coinOi, share, tape, [mem]] = await Promise.all([market(t.symbol, now), oi(t.symbol), series("account-ratio", { symbol: t.symbol, period: "5min", limit: "50" }, (x) => +x.buyRatio), pub("recent-trade", { symbol: t.symbol, limit: "1000" }), db(`overwatch_state?trade_id=eq.${encodeURIComponent(t.id)}&symbol=eq.${t.symbol}&side=eq.${t.side}`)]);
        // Named by coin first, Bot ID pasted later: a Get out already given still counts.
        if (!mem && t.id.startsWith("grid:")) mem = (await db(`overwatch_state?symbol=eq.${t.symbol}&side=eq.${t.side}&state=eq.GET%20OUT&trade_id=like.bot:open:*`)).find((r: Dict) => Math.abs(Number(r.trade_id.split(":")[2]) - t.opened) < 90);
        if (now - (coin.m5.at(-1)?.t ?? 0) > 1200) throw new Error("price data is old");
        if (!t.mark) t.mark = coin.m5.at(-1)!.c;
        const side = (d: string) => tape.filter((x) => x.side === d).reduce((a, x) => a + +x.size * +x.price, 0), times = tape.map((x) => +x.time);
        const input: Input = { trade: t, coin, btc, oi: coinOi, btcOi, longShare: share, taker: tape.length ? { buy: side("Buy"), sell: side("Sell"), mins: Math.max(1, (Math.max(...times) - Math.min(...times)) / 60000) } : null, peakPnl: +(mem?.peak_pnl ?? 0), now };
        const a = analyse(input), f = a.facts as Dict, lost = broke(mem?.level == null ? null : +mem.level, t.side, coin.m15.at(-1)!.c);
        const breaks = t.pnl > 0 ? 0 : +(mem?.breaks ?? 0) + (lost ? 1 : 0),   // back in profit wipes the slate
          seen = exits(a.raw, f, breaks).length > 0 && !bouncing(t.side, t.mark, coin.m15.at(-1)!.c),
          reasons = exits(a.raw, f, breaks, seen && (mem?.state === "GET OUT" || !!mem?.exit_seen)), held = !reasons.length && mem?.state === "GET OUT" && t.pnlPct <= -5, verdict = held ? "GET OUT" : temper(a.raw, t.pnlPct, reasons);
        if (held) reasons.push("you are still losing and nothing has cleared since I said it");   // no more on, off, on, off
        if (reasons.length) f.exitReasons = reasons;
        // First look: say what it is now. Waiting for a second read is only for later changes.
        const prev: Mem = mem ?? { state: verdict, pending: null, pending_n: 0, calm_n: 0 }, next = step(prev, verdict, a.score);
        if (lost) { f.levelBroken = +mem.level; if (next.state === "HEALTHY") Object.assign(next, { state: "WATCH", pending: null, pending_n: 0, calm_n: 0, changed: true }); }
        const age = (k: string) => (mem?.[k] ? now - Date.parse(mem[k]) / 1000 : Infinity);
        const jolt = a.facts.btc.shock && age("last_shock_at") > 2700;
        const why = !mem ? "first look" : lost ? "my level broke" : next.changed ? (prev.state === "GET OUT" ? "I take back Get out: the reason for it has gone" : `was ${prev.state.toLowerCase()}`) : jolt ? "Bitcoin just made a big move" : age("last_msg_at") >= (reasons.length ? 3540 : 1740) ? (reasons.length ? "still open" : "30 minute update") : "";
        const iso = new Date(now * 1000).toISOString(), text = say(next.state, a.facts, why);
        await db("overwatch_state?on_conflict=trade_id", "POST", { trade_id: t.id, symbol: t.symbol, side: t.side, state: next.state, pending: next.pending, pending_n: next.pending_n, calm_n: next.calm_n, peak_pnl: a.peak, breaks, exit_seen: seen, level: why || mem?.level == null ? a.facts.turnLevel : mem.level, last_text: `${text}\n${board(a.votes)}`, updated_at: iso, last_msg_at: why ? iso : mem?.last_msg_at ?? null, last_shock_at: jolt ? iso : mem?.last_shock_at ?? null }, "resolution=merge-duplicates,return=minimal");
        await db("overwatch_log", "POST", { trade_id: t.id, symbol: t.symbol, side: t.side, at: iso, price: t.mark, state: next.state, raw: a.raw, score: a.score, votes: a.votes, facts: a.facts, sent: why || null });
        if (why && cfg?.live) await db("bybit_alerts", "POST", { key: `ow:${t.id}`, text, kind: next.changed || lost || jolt || !mem ? "ow_change" : "ow_update", facts: { state: next.state, why, score: a.score, votes: a.votes, ...a.facts } });
        done.push({ symbol: t.symbol, state: next.state, raw: a.raw, score: a.score, why });
      } catch (e) {
        if (t.id.startsWith("bot:") && /symbol|10001/i.test((e as Error).message)) {
          const n = acct.snapshot.fresh;
          await db(`overwatch_manual?open_id=eq.${encodeURIComponent(n.id)}`, "DELETE").catch(() => null);
          if (cfg?.live) await db("bybit_alerts", "POST", { key: `new:${n.id}`, kind: "ask_coin", facts: n, text: `I can't find ${t.symbol} on Bybit futures. Which coin is your new bot?` }).catch(() => null);
          continue;
        }
        done.push({ symbol: t.symbol, error: (e as Error).message }); console.error(t.symbol, e); }
    }
    const bad = done.find((d) => d.error);
    await db("overwatch_config?id=eq.1", "PATCH", bad ? { last_error: `${bad.symbol}: ${bad.error}`.slice(0, 200) } : { last_ok: new Date(now * 1000).toISOString(), last_error: null });
    await grade(now).catch((e) => console.error("grading", e));
    return Response.json({ ok: !done.some((d) => d.error), done });
  } catch (e) { console.error(e); return Response.json({ ok: false, error: (e as Error).message, done }, { status: 500 }); }
});
