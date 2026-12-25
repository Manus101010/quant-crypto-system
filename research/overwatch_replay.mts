import fs from "node:fs";
import { analyse, step } from "../supabase/functions/overwatch/core.ts";
const D: any = {};
for (const f of process.argv.slice(2)) { const raw = JSON.parse(fs.readFileSync(f, "utf8")).result, j = JSON.parse(raw.match(/\n(\[\{.*\}\])\n/s)[1])[0].j;
  for (const [s, str] of Object.values(j) as any) { const b = str.split(";").map((r: string) => { const [t, o, h, l, c, v] = r.split(" ").map(Number); return { t, o, h, l, c, v }; }).sort((a: any, b: any) => a.t - b.t); const m = (b[1].t - b[0].t) / 60; (D[s] ??= {})[m] = b; } }
const full = Object.keys(D).filter((s) => [5, 15, 60, 240].every((m) => D[s][m]?.length >= (m === 240 ? 215 : 280)) && !/^(NVDA|MSTR|SOXL)/.test(s));
const btc = D.BTCUSDT, end = Math.min(...full.map((s) => D[s][5].at(-1).t)), W = 3 * 86400, start = end - W;
const cut = (b: any[], mins: number, now: number) => { let hi = b.length; while (hi && b[hi - 1].t + mins * 60 > now) hi--; return b.slice(Math.max(0, hi - 200), hi); };
const mk = (x: any, now: number) => ({ m5: cut(x[5], 5, now), m15: cut(x[15], 15, now), h1: cut(x[60], 60, now), h4: cut(x[240], 240, now) });
console.log("coins", full.length - 1, full.filter((s) => s !== "BTCUSDT").join(" "), new Date(start * 1000).toISOString(), new Date(end * 1000).toISOString());
const reads: any[] = [], trades: any[] = [];
for (const s of full) if (s !== "BTCUSDT") {
  const c5 = D[s][5], px = new Map(c5.map((b: any) => [b.t + 300, b]));
  const A: any = { long: {}, short: {} };
  for (let now = start; now <= end; now += 300) { const coin = mk(D[s], now), B = mk(btc, now); if (coin.h4.length < 60) continue;
    for (const side of ["long", "short"] as const) { const p = coin.m5.at(-1)!.c, a = analyse({ trade: { id: "x", symbol: s, side, mark: p, pnl: 0, pnlPct: 0, entry: null, liq: 0, notional: 0, equity: 100, opened: now }, coin, btc: B, oi: [], btcOi: [], longShare: [], taker: null, peakPnl: 0, now } as any); A[side][now] = { p, raw: a.raw, score: a.score, votes: a.votes, tr: a.facts.trend }; } }
  for (const side of ["long", "short"] as const) { const d = side === "long" ? 1 : -1, S = A[side], ts = Object.keys(S).map(Number);
    for (const t of ts) if (t % 900 === 0) { const f = (h: number) => S[t + h * 3600] ? d * 100 * (S[t + h * 3600].p / S[t].p - 1) : null; const r3 = f(3); if (r3 == null) continue; let mae = 0; for (let k = t + 300; k <= t + 10800; k += 300) { const b: any = px.get(k); if (b) mae = Math.min(mae, d * 100 * ((d > 0 ? b.l : b.h) / S[t].p - 1)); } reads.push({ s, side, t, ...S[t], r1: f(1), r3, mae }); }
    for (const t of ts) if (t % 10800 === 0 && S[t].tr.m15 === "with" && S[t].tr.h1 === "with") { let m: any = { state: "HEALTHY", pending: null, pending_n: 0, calm_n: 0 }, changes = 0, x: any = null, w: any = null, mid: any = null, n = 0, best = 0, tr: any = null; const pn = (k: number) => d * 100 * (S[k].p / S[t].p - 1);
      const last = t + 21600; if (!S[last]) continue;
      for (let k = t; k <= last; k += 300) { if (!S[k]) continue; m = step(m, S[k].raw, S[k].score); if (m.changed) changes++; const g = pn(k); best = Math.max(best, g); if (w == null && m.state !== "HEALTHY") w = g; if (x == null && m.state === "ROLLING OVER") { x = g; n = k - t; } if (mid == null && S[k].votes.trend === 2) mid = g; if (tr == null && best >= 3 && best - g >= 5) tr = g; }
      trades.push({ s, side, t, changes, hold: pn(last), w, x, n, mid, tr, best }); } } }
const avg = (a: number[]) => a.length ? a.reduce((x, y) => x + y, 0) / a.length : NaN, med = (a: number[]) => [...a].sort((x, y) => x - y)[a.length >> 1], f2 = (x: number) => x.toFixed(2);
const show = (n: string, r: any[]) => { const by: any = {}; r.forEach((q) => (by[q.s] ??= []).push(q.r3)); const coin = Object.values(by).map((z: any) => avg(z)); console.log(n.padEnd(34), String(r.length).padStart(6), "1h", f2(avg(r.map((q) => q.r1))), "3h", f2(avg(r.map((q) => q.r3))), "med3h", f2(med(r.map((q) => q.r3)) ?? NaN), "worst drop avg", f2(avg(r.map((q) => q.mae))), "drop>3%", (100 * avg(r.map((q) => +(q.mae <= -3)))).toFixed(0) + "%", "coins", coin.length); };
console.log("\nALL READS (both sides)"); show("all", reads); for (const z of ["HEALTHY", "WATCH", "ROLLING OVER"]) show(z, reads.filter((r) => r.raw === z));
const T = reads.filter((r) => r.tr.h1 === "with" && r.tr.h4 !== "against"); console.log("\nTRADES WITH THE 1H TREND"); show("all", T); for (const z of ["HEALTHY", "WATCH", "ROLLING OVER"]) show(z, T.filter((r) => r.raw === z));
console.log("\nEACH HELPER, with 1h trend: vote 0 vs max seen"); for (const v of Object.keys(T[0].votes)) { const mx = Math.max(...T.map((r) => r.votes[v])); if (!mx) { console.log(v, "never fires here"); continue; } for (let q = 0; q <= mx; q++) show(`${v} = ${q}`, T.filter((r) => r.votes[v] === q)); }
console.log("\nSIMULATED 6H TRADES", trades.length, "coins", new Set(trades.map((t) => t.s)).size); const e = (k: string) => trades.map((t) => t[k] ?? t.hold);
for (const [n, k] of [["hold 6h", "hold"], ["exit on WATCH", "w"], ["exit on ROLLING OVER", "x"], ["exit on 15m midline/slope", "mid"], ["5% trail after +3%", "tr"]]) console.log(n.padEnd(28), "avg", f2(avg(e(k))), "median", f2(med(e(k))), "worst", f2(Math.min(...e(k))), "win", (100 * avg(e(k).map((x: number) => +(x > 0)))).toFixed(0) + "%", "triggered", trades.filter((t) => t[k] != null).length);
const X = trades.filter((t) => t.x != null); console.log("after ROLLING OVER fired: avoided avg", f2(avg(X.map((t) => t.x - t.hold))), "right", X.filter((t) => t.hold < t.x).length, "of", X.length, "hours in", f2(avg(X.map((t) => t.n)) / 3600)); console.log("view changes per 6h trade", f2(avg(trades.map((t) => t.changes))), "max", Math.max(...trades.map((t) => t.changes)));
fs.writeFileSync("reads.json", JSON.stringify({ reads, trades }));
