// Overwatch: six helpers read an open trade and vote; the lead turns votes into a state.
// Pure maths on public market data. No orders, no account access. Thresholds are untested
// starting points: every read is logged and graded so they can be tuned (docs/OVERWATCH.md).
export type Bar = { t: number; o: number; h: number; l: number; c: number; v: number };
type Dict = Record<string, any>;
export type Trade = { id: string; symbol: string; side: "long" | "short"; mark: number; pnl: number; pnlPct: number; entry: number | null; liq: number; notional: number; equity: number; opened: number; grid?: { low: number; high: number; profit: number; open: number; fills: number; cells?: number; lev?: number; stop?: number; stopPct?: number; trail?: number; trailAt?: number; tp?: number } };
export type Market = { m5: Bar[]; m15: Bar[]; h1: Bar[]; h4: Bar[] };
export type Input = { trade: Trade; coin: Market; btc: Market; oi: { t: number; v: number }[]; btcOi: { t: number; v: number }[]; longShare: { t: number; v: number }[]; taker: { buy: number; sell: number; mins: number } | null; peakPnl: number; now: number };

const last = <T>(a: T[], n = 0) => a[a.length - 1 - n];
const sum = (a: number[]) => a.reduce((x, y) => x + y, 0);
const mean = (a: number[]) => sum(a) / a.length;
const sd = (a: number[]) => { const m = mean(a); return Math.sqrt(mean(a.map((x) => (x - m) ** 2))); };
const median = (a: number[]) => { const b = [...a].sort((x, y) => x - y), k = b.length >> 1; return b.length % 2 ? b[k] : (b[k - 1] + b[k]) / 2; };
export const ema = (a: number[], n: number) => { const k = 2 / (n + 1), r: number[] = []; a.forEach((x, i) => r.push(i ? x * k + r[i - 1] * (1 - k) : x)); return r; };
export const sma = (a: number[], n: number, back = 0) => { const e = a.length - back; return e < n ? NaN : mean(a.slice(e - n, e)); };
export function atr(b: Bar[], n = 14): number { let r = b[0].h - b[0].l; for (let i = 1; i < b.length; i++) { const p = b[i - 1].c, tr = Math.max(b[i].h - b[i].l, Math.abs(b[i].h - p), Math.abs(b[i].l - p)); r += (tr - r) / Math.min(n, i + 1); } return r; }
export function rsi(c: number[], n = 14): number[] { let u = 0, d = 0; const r = [50]; for (let i = 1; i < c.length; i++) { const x = c[i] - c[i - 1]; u += (Math.max(x, 0) - u) / Math.min(n, i); d += (Math.max(-x, 0) - d) / Math.min(n, i); r.push(u + d ? (100 * u) / (u + d) : 50); } return r; }
export function sarUp(b: Bar[]): boolean {
  let up = b[1].c >= b[0].c, af = 0.02, ep = up ? b[0].h : b[0].l, s = up ? b[0].l : b[0].h;
  for (let i = 1; i < b.length; i++) {
    s += af * (ep - s);
    s = up ? Math.min(s, b[i - 1].l, b[Math.max(0, i - 2)].l) : Math.max(s, b[i - 1].h, b[Math.max(0, i - 2)].h);
    if (up ? b[i].l < s : b[i].h > s) { up = !up; s = ep; ep = up ? b[i].h : b[i].l; af = 0.02; }
    else if (up ? b[i].h > ep : b[i].l < ep) { ep = up ? b[i].h : b[i].l; af = Math.min(0.2, af + 0.02); }
  }
  return up;
}
// Closed candles only: an unfinished candle can change its mind.
export const closed = (b: Bar[], mins: number, now: number) => [...b].sort((x, y) => x.t - y.t).filter((x) => x.t + mins * 60 <= now);
// Work in log prices, mirrored for shorts, so "up" always means "good for the trade".
export const view = (b: Bar[], dir: number): Bar[] => b.map((x) => { const f = (p: number) => dir * Math.log(p); return { t: x.t, v: x.v, o: f(x.o), c: f(x.c), h: dir > 0 ? f(x.h) : f(x.l), l: dir > 0 ? f(x.l) : f(x.h) }; });

type Pivot = { i: number; p: number };
export function pivots(b: Bar[], w = 2) {
  const hi: Pivot[] = [], lo: Pivot[] = [];
  for (let i = w; i < b.length - w; i++) {
    const n = [...b.slice(i - w, i), ...b.slice(i + 1, i + 1 + w)];
    if (n.every((x) => x.h < b[i].h)) hi.push({ i, p: b[i].h });
    if (n.every((x) => x.l > b[i].l)) lo.push({ i, p: b[i].l });
  }
  return { hi, lo };
}
// Lower high, then a close under the last swing low.
export function structure(b: Bar[]) {
  const { hi, lo } = pivots(b), a = atr(b), lowerHigh = hi.length > 1 && last(hi).p < last(hi, 1).p;
  const floor = lo.length ? last(lo).p : NaN;
  return { lowerHigh, broken: lowerHigh && last(b).c < floor - 0.1 * a, floor, ceiling: hi.length ? last(hi).p : NaN };
}
export function trend(b: Bar[]) {
  const c = b.map((x) => x.c), a = atr(b), e9 = ema(c, 9), e20 = ema(c, 20), e50 = ema(c, 50);
  const mid = sma(c, 20), lostMid = last(c) < mid && last(c, 1) < sma(c, 20, 1);
  const s = sd(c.slice(-20));
  return { slope: (last(e20) - last(e20, 3)) / a, stackUp: last(e9) > last(e20) && last(e20) > last(e50), e9below: last(e9) < last(e20), mid, lostMid, sarUp: sarUp(b), rsi: last(rsi(c)), aboveBand: last(c) > mid + 2 * s, atr: a, c: last(c) };
}

const rets = (b: Bar[]) => { const m = new Map<number, number>(); for (let i = 1; i < b.length; i++) m.set(b[i].t, Math.log(b[i].c / b[i - 1].c)); return m; };
const pairs = (a: Bar[], b: Bar[], n: number) => { const x = rets(a), y = rets(b); return [...x.keys()].filter((t) => y.has(t)).slice(-n).map((t) => [x.get(t)!, y.get(t)!]); };
const clip = (a: number[]) => { const m = median(a), r = 1.4826 * median(a.map((x) => Math.abs(x - m))) || 1e-9; return a.map((x) => Math.max(m - 4 * r, Math.min(m + 4 * r, x))); };
export function link(p: number[][]) {
  if (p.length < 30) return { beta: NaN, rho: NaN };
  const x = clip(p.map((q) => q[0])), y = clip(p.map((q) => q[1])), mx = mean(x), my = mean(y);
  const cov = mean(x.map((v, i) => (v - mx) * (y[i] - my))), sx = sd(x), sy = sd(y);
  return { beta: cov / (sy * sy || 1e-12), rho: cov / (sx * sy || 1e-12) };
}

export function bitcoin(i: Input, dir: number) {
  const m15 = i.btc.m15, p = pairs(i.coin.m15, m15, 96), { beta, rho } = link(p.slice(0, -12));
  const r15 = [...rets(m15).values()], move = last(r15), typical = sd(r15.slice(-97, -1));
  const v = view(m15, 1), h1 = trend(view(i.btc.h1, 1)), h4 = trend(view(i.btc.h4, 1)), t = trend(v);
  const ch = (b: Bar[], n: number) => 100 * (last(b).c / last(b, n).c - 1);
  const part = beta * sum(p.slice(-4).map((q) => q[1])), whole = sum(p.slice(-4).map((q) => q[0]));
  const share = Math.abs(part) / (Math.abs(part) + Math.abs(whole - part) || 1e-9);
  const driver = !(rho === rho) ? "unknown" : rho < 0.3 ? "own" : rho >= 0.6 && share >= 0.6 ? "bitcoin" : "mixed";
  const shock = Math.abs(move) >= 2.5 * typical && Math.abs(move) >= 0.004;
  const against = Math.sign(move) === -dir;
  return { price: last(i.btc.m5).c, ch15: 100 * move, ch1h: ch(m15, 4), ch4h: ch(m15, 16), trend15: t.slope > 0.3 ? "up" : t.slope < -0.3 ? "down" : "flat", trend1h: h1.slope > 0.3 ? "up" : h1.slope < -0.3 ? "down" : "flat", trend4h: h4.slope > 0.3 ? "up" : h4.slope < -0.3 ? "down" : "flat", beta, rho, driver, shock, against, vote: shock && against ? (driver === "own" ? 1 : 2) : driver !== "own" && (dir > 0 ? t.slope < -0.3 && h1.slope < 0 : t.slope > 0.3 && h1.slope > 0) ? 1 : 0 };
}
export function strength(i: Input, dir: number, beta: number) {
  const b = beta === beta ? beta : 1, p = pairs(i.coin.m15, i.btc.m15, 190).map((q) => q[0] - b * q[1]);
  const line: number[] = []; p.reduce((a, x) => (line.push(a + x * dir), a + x * dir), 0);
  const e20 = ema(line, 20), e50 = ema(line, 50), s = sd(p.slice(-96)) || 1e-9;
  const z = (n: number) => (dir * sum(p.slice(-n))) / (s * Math.sqrt(n)), slope = (last(e20) - last(e20, 4)) / (2 * s);
  // How the coin behaves on Bitcoin's 5m candles that go against the trade, last 3 hours.
  const bad = pairs(i.coin.m5, i.btc.m5, 36).filter((q) => q[1] * dir < 0), btcBad = 100 * sum(bad.map((q) => q[1])), coinBad = 100 * sum(bad.map((q) => q[0]));
  const hold = dir * coinBad >= 0, weak = bad.length >= 12 && dir * coinBad < 0 && Math.abs(coinBad) >= 1.2 * Math.max(Math.abs(b), 0.5) * Math.abs(btcBad);
  const fade = [last(line) < last(e20) && slope < 0, weak, z(4) <= -1.5, last(line) < Math.max(...line.slice(-13, -1)) - 2 * s && slope < 0].filter(Boolean).length;
  const lost = last(line) < last(e50) && z(12) <= -2;
  return { verdict: lost ? "lost" : fade >= 2 ? "fading" : last(line) > last(e20) && slope > 0 ? "strong" : "steady", btcBad, coinBad, hold, ch1hVsBtc: 100 * (sum(pairs(i.coin.m15, i.btc.m15, 4).map((q) => q[0] - q[1]))), vote: lost ? 2 : fade >= 2 ? 1 : 0 };
}
export function candles(b: Bar[]) {
  const x = last(b), a = atr(b), range = x.h - x.l || 1e-9, body = Math.abs(x.c - x.o), top = x.h - Math.max(x.o, x.c), q = last(b, 1);
  const near = x.h >= Math.max(...b.slice(-20).map((y) => y.h)) - 0.3 * a;
  const out: string[] = [];
  if (near && top >= 2 * body && range >= 0.8 * a && x.c < x.l + range / 3) out.push("rejection wick at the high");
  if (near && x.c < x.o && q.c > q.o && x.c <= q.o && x.o >= q.c - 0.05 * a && body >= 0.7 * a) out.push("engulfing candle at the high");
  const bodies = [2, 1, 0].map((n) => Math.abs(last(b, n).c - last(b, n).o));
  if (near && bodies[0] > bodies[1] && bodies[1] > bodies[2] && bodies[2] <= 0.3 * a) out.push("candles shrinking near the high");
  return out;
}
export function volume(b: Bar[], raw: Bar[]) {
  const v = raw.map((x) => x.v), base = median(v.slice(-97, -1)) || 1e-9, rel = last(v) / base, a = atr(b), x = last(b), { hi } = pivots(b);
  const climax = rel >= 3 && x.h - x.l >= 2 * a && x.c < (x.h + x.l) / 2 && x.h >= Math.max(...b.slice(-50).map((y) => y.h));
  const weakPush = hi.length > 1 && last(hi).p > last(hi, 1).p && v[last(hi).i] < 0.8 * v[last(hi, 1).i];
  return { rel, climax, weakPush };
}
export function flow(i: Input, dir: number) {
  const back = (a: { t: number; v: number }[], s: number) => { const n = last(a); const o = a.filter((x) => x.t <= n.t - s); return o.length ? last(o) : null; };
  const o = i.oi.length ? back(i.oi, 3600) : null, oi1h = o ? 100 * (last(i.oi).v / o.v - 1) : null;
  const l = i.longShare.length ? back(i.longShare, 3600) : null;
  const px1h = 100 * (last(i.coin.m15).c / last(i.coin.m15, 4).c - 1), a = 100 * atr(view(i.coin.h1, 1));
  const delta = i.taker && i.taker.buy + i.taker.sell > 0 ? (100 * (i.taker.buy - i.taker.sell)) / (i.taker.buy + i.taker.sell) : null;
  const loading = oi1h != null && oi1h >= 5 && dir * px1h <= -a;
  return { oi1h, px1h, delta, deltaMins: i.taker?.mins ?? null, longShare: i.longShare.length ? 100 * last(i.longShare).v : null, longShareWas: l ? 100 * l.v : null, against: loading };
}
// Overheated? And did he get in late? Counts towards WATCH, never towards "rolling over":
// a stretched coin can keep running, it just has further to fall.
export function stretch(c15: Bar[], h1: ReturnType<typeof trend>, h4: ReturnType<typeof trend>, rel: number, i: Input, dir: number) {
  const at = c15.filter((b) => b.t + 900 <= i.trade.opened), c = (at.length >= 20 ? at : c15).map((b) => b.c), from = i.trade.entry ? dir * Math.log(i.trade.entry) : last(c);
  const mid = sma(c, 20), entryAbove = 100 * (from - mid), entryAtr = (from - mid) / atr(at.length >= 20 ? at : c15), nowAbove = 100 * (last(c15).c - sma(c15.map((b) => b.c), 20));
  const hot = h1.rsi >= 80 && h1.aboveBand ? 2 : h1.rsi >= 75 || (h1.aboveBand && h4.aboveBand) ? 1 : 0;
  const late = entryAtr >= 3, losing = i.trade.pnl < 0;
  return { hot, late, entryAbove, nowAbove, blowoff: rel >= 10, vote: hot + (hot && rel >= 10 ? 1 : 0) + (late && losing ? 1 : 0) };
}
// Our own estimate, not CoinGlass: new open interest placed at its price, with guessed leverage.
export function clusters(bars: Bar[], oi: { t: number; v: number }[], price: number) {
  const px = new Map(bars.map((x) => [x.t, x])), levels: { p: number; w: number; long: boolean; t: number }[] = [];
  for (let k = 1; k < oi.length; k++) {
    const d = oi[k].v - oi[k - 1].v, b = px.get(oi[k - 1].t); if (d <= 0 || !b) continue;
    const m = (b.h + b.l + b.c) / 3;
    for (const [lev, w] of [[10, 0.2], [25, 0.3], [50, 0.3], [100, 0.2]]) for (const long of [true, false]) levels.push({ p: m * (1 + (long ? -1 : 1) * (1 / lev - 0.004)), w: (d * m * w) / 2, long, t: b.t });
  }
  const live = levels.filter((x) => !bars.some((b) => b.t > x.t && (x.long ? b.l <= x.p : b.h >= x.p)) && Math.abs(x.p / price - 1) < 0.06);
  const top = (long: boolean) => { const g = new Map<number, number>(), s = price * 0.0025; for (const x of live) if (x.long === long) { const k = Math.round(x.p / s) * s; g.set(k, (g.get(k) ?? 0) + x.w); } const e = [...g].sort((a, b) => b[1] - a[1])[0]; return e ? { price: Math.round(e[0]), away: 100 * (e[0] / price - 1) } : null; };
  const t = (long: boolean) => sum(live.filter((x) => x.long === long).map((x) => x.w)), all = t(true) + t(false);
  return all ? { below: top(true), above: top(false), belowShare: (100 * t(true)) / all } : null;
}

// What Bybit says about one grid bot. Percentages arrive as fractions (0.2 is 20%).
export function gridOf(g: Dict): NonNullable<Trade["grid"]> {
  const n = (k: string) => Number(g[k] || 0), eq = n("equity"), exit = n("trailing_stop_exit_equity"), trail = 100 * n("trailing_stop_per");
  return { low: n("min_price"), high: n("max_price"), profit: n("grid_profit"), open: n("unrealised_pnl"), fills: n("arbitrage_num"), cells: n("cell_number") || undefined, lev: n("leverage") || undefined,
    stop: n("stop_loss_price") || undefined, stopPct: 100 * n("stop_loss_per") || undefined, tp: n("take_profit_price") || undefined,
    // Bybit's exit level is in money; this is the profit or loss on the bot when it gets there.
    trail: trail || undefined, trailAt: trail && exit && eq ? 100 * ((1 + n("pnl_per")) * exit / eq - 1) : undefined };
}

export function analyse(i: Input) {
  const dir = i.trade.side === "long" ? 1 : -1, back = (x: number) => Math.exp(dir * x);
  const c5 = view(i.coin.m5, dir), c15 = view(i.coin.m15, dir), T = { m15: trend(c15), h1: trend(view(i.coin.h1, dir)), h4: trend(view(i.coin.h4, dir)) };
  const s15 = structure(c15), s5 = structure(c5), btc = bitcoin(i, dir), rs = strength(i, dir, btc.beta), vol = volume(c15, i.coin.m15), can = candles(c15), fl = flow(i, dir);
  const peak = Math.max(i.peakPnl, i.trade.pnl), base = i.trade.equity - i.trade.pnl, meaningful = peak >= 0.03 * base;
  const giveBack = meaningful ? (100 * (peak - i.trade.pnl)) / peak : 0;
  const st = stretch(c15, T.h1, T.h4, vol.rel, i, dir);
  const rolling = (t: typeof T.h1) => t.lostMid || (!t.sarUp && t.slope < 0.3);
  const votes: Dict = {
    structure: s15.broken ? 3 : s5.broken ? 1 : 0,
    trend: T.m15.lostMid || T.m15.slope < -0.3 ? 2 : !T.m15.sarUp || T.m15.e9below ? 1 : 0,
    higher: (rolling(T.h1) ? 1 : 0) + (rolling(T.h4) ? 1 : 0),
    candles: can.length ? 1 : 0,
    volume: vol.climax || vol.weakPush || fl.against ? 1 : 0,
    bitcoin: btc.vote, strength: rs.vote,
    grid: giveBack >= 40 ? 2 : giveBack >= 25 ? 1 : 0, stretched: st.vote,
  };
  const score = sum(Object.values(votes) as number[]), turn = score - st.vote;
  const raw = turn >= 6 && (votes.structure >= 3 || (votes.structure && votes.trend === 2)) ? "ROLLING OVER" : score >= 4 ? "WATCH" : "HEALTHY";
  const g = i.trade.grid;
  // Nearest level that would count against the trade: the last swing or the Bollinger midline.
  const near = [s15.floor, T.m15.mid].filter((x) => x < T.m15.c);
  return {
    raw, score, votes, peak,
    facts: {
      symbol: i.trade.symbol, side: i.trade.side, price: i.trade.mark, pnl: i.trade.pnl, pnlPct: i.trade.pnlPct, entry: i.trade.entry, liq: i.trade.liq, hours: (i.now - i.trade.opened) / 3600,
      peakPnl: peak, giveBackPct: giveBack, exposure: i.trade.equity > 0 ? i.trade.notional / i.trade.equity : null, grid: g ?? null,
      trend: { m15: word(T.m15), h1: word(T.h1), h4: word(T.h4), rsi1h: dir > 0 ? T.h1.rsi : 100 - T.h1.rsi, stretched1h: T.h1.aboveBand, stretched4h: T.h4.aboveBand, midline15: back(T.m15.mid) },
      turnLevel: back(near.length ? Math.max(...near) : last(c15).l), lastSwing: s15.ceiling === s15.ceiling ? back(s15.ceiling) : null, madeWeakerSwing: s15.lowerHigh, broken15: s15.broken,
      candles: can, stretch: st, volume: vol, flow: fl, btc, rs, heat: clusters(i.btc.m5, i.btcOi, btc.price),
    },
  };
}
const word = (t: { slope: number; lostMid: boolean; sarUp: boolean }) => (t.lostMid || t.slope < -0.3 ? "against" : t.slope > 0.3 && t.sarUp ? "with" : "flat");

// The price he was told would change the view. It only moves when a message goes out, so a
// 15m close beyond it is always reported instead of quietly being replaced by a new level.
export const broke = (level: number | null | undefined, side: string, close: number) => level != null && level > 0 && (side === "long" ? close < level : close > level);

// Two reads in a row to escalate, three calm reads to relax: no flip flopping.
export type Mem = { state: string; pending: string | null; pending_n: number; calm_n: number };
const rank: Dict = { HEALTHY: 0, WATCH: 1, "ROLLING OVER": 2, "GET OUT": 3 };
export const MAX_LOSS = 25;                       // his own rule: a trade may lose at most 25%
// Reasons to be out that don't depend on guessing where price goes next.
// Past his loss limit counts at once. Anything read off the chart needs two reads in a row, and
// doesn't count while price is already moving back his way (26 Dec: called at the very top).
export const bouncing = (side: string, mark: number, close: number) => (side === "short" ? mark < close * 0.997 : mark > close * 1.003);
export function exits(raw: string, f: Dict, breaks: number, confirmed = true): string[] {
  const loss = -f.pnlPct, o: string[] = [];
  if (loss >= MAX_LOSS) o.push(`you are down ${loss.toFixed(1)}%, past your own ${MAX_LOSS}% limit`);
  if (!confirmed) return o;
  if (breaks >= 2 && loss >= BREAK_OUT) o.push(`${breaks} of the levels I gave you have broken`);
  if (raw === "ROLLING OVER" && loss >= 10) o.push("the turn against you is confirmed on the 15m and you are losing");
  if (f.hours >= 3 && loss >= 10) o.push(`it has been open ${span(f.hours)}, longer than your 1 to 3 hour trades, and it is losing`);
  return o;
}
// Two broken levels and a smaller loss is a warning, not yet a Get out (28 Dec: Get out on FIGHT at
// 5.3% down, which never passed 8.3% down and was 8.3% up two hours later).
export const BREAK_WARN = 5, BREAK_OUT = 10;
export const broken = (pnlPct: number, breaks: number) => breaks >= 2 && -pnlPct >= BREAK_WARN && -pnlPct < BREAK_OUT;

// Everything one read decides, apart from the two reads in a row that step() asks for.
export function decide(mem: Dict | null | undefined, raw: string, f: Dict, pnl: number, lost: boolean, bounce: boolean) {
  const breaks = pnl > 0 ? 0 : +(mem?.breaks ?? 0) + (lost ? 1 : 0);      // back in profit wipes the slate
  const soft = broken(f.pnlPct, breaks) && !bounce;
  const seen = (exits(raw, f, breaks).length > 0 || soft) && !bounce;
  const reasons = exits(raw, f, breaks, seen && (mem?.state === "GET OUT" || !!mem?.exit_seen));
  const held = !reasons.length && mem?.state === "GET OUT" && f.pnlPct <= -5;
  let verdict = held ? "GET OUT" : temper(raw, f.pnlPct, reasons);
  if (soft && rank[verdict] < rank["ROLLING OVER"]) verdict = "ROLLING OVER";
  if (held) reasons.push("you are still losing and nothing has cleared since I said it");   // no more on, off, on, off
  return { breaks, seen, reasons, verdict };
}
export const span = (h: number) => { const m = Math.round(h * 60); return m < 60 ? `${m}m` : `${Math.floor(m / 60)}h ${m % 60}m`; };
// The chart can look fine while the trade is not: a loss of 10% is never "healthy".
export const temper = (raw: string, pnlPct: number, why: string[]) => (why.length ? "GET OUT" : raw === "HEALTHY" && pnlPct <= -10 ? "WATCH" : raw);
export function step(m: Mem, raw: string, score: number): Mem & { changed: boolean } {
  if (raw === "GET OUT") return { state: raw, pending: null, pending_n: 0, calm_n: 0, changed: m.state !== raw };
  if (rank[raw] > rank[m.state]) { const n = m.pending === raw || (m.pending && rank[m.pending] > rank[m.state]) ? m.pending_n + 1 : 1; return n >= 2 ? { state: raw, pending: null, pending_n: 0, calm_n: 0, changed: true } : { ...m, pending: raw, pending_n: n, calm_n: 0, changed: false }; }
  // A Get out whose reason is gone is taken back after two reads, not left hanging.
  if (m.state === "GET OUT") { const n = m.calm_n + 1; return n >= 2 ? { state: raw, pending: null, pending_n: 0, calm_n: 0, changed: true } : { ...m, pending: null, pending_n: 0, calm_n: n, changed: false }; }
  const calmer = rank[raw] < rank[m.state] && (raw !== "HEALTHY" || score <= 3), n = calmer ? m.calm_n + 1 : 0;
  return n >= 3 ? { state: raw, pending: null, pending_n: 0, calm_n: 0, changed: true } : { ...m, pending: null, pending_n: 0, calm_n: n, changed: false };
}

const px = (x: number) => (x >= 1000 ? Math.round(x).toLocaleString("en-US") : String(Number(x.toPrecision(4))));
const pc = (x: number, n = 2) => `${x >= 0 ? "+" : ""}${x.toFixed(n)}%`;
const short = (x: number) => String(Number(x.toFixed(2)));
// The stops he has on the bot. Bybit takes a stop as a price or as a % loss, and Trailing Stop is its own button.
function stops(g: Dict): string {
  const o: string[] = [];
  if (g.stop) o.push(`Stop ${px(g.stop)}`);
  if (g.stopPct) o.push(`Stop Loss ${short(g.stopPct)}%`);
  if (g.trail) o.push(`Trailing Stop ${short(g.trail)}%${g.trailAt != null ? `, closes at about ${pc(g.trailAt, 1)}` : ""}`);
  return o.length ? o.join(". ") : "NO STOP LOSS SET";
}
// Backup wording, used whenever Claude can't or shouldn't write it.
export function say(state: string, f: Dict, why: string): string {
  const L = f.side === "long", o: string[] = [];
  o.push(`${f.symbol} ${f.side}: ${state}${why ? ` (${why})` : ""}`);
  o.push(`P&L ${f.pnl >= 0 ? "+" : ""}${f.pnl.toFixed(2)} USDT (${pc(f.pnlPct)}), price ${px(f.price)}${f.giveBackPct >= 10 ? `, ${f.giveBackPct.toFixed(0)}% given back from the peak` : ""}`);
  if (f.hours != null) o.push(`Open ${span(f.hours)}`);
  if (f.grid) { const g = f.grid; o.push(`Grid ${px(g.low)} to ${px(g.high)}${g.cells ? `, ${g.cells} grids` : ""}${g.lev ? `, ${g.lev}x` : ""}. ${stops(g)}${f.liq > 0 ? `, liquidation ${px(f.liq)}` : ""}`); }
  if (f.exitReasons?.length) o.push(`My view: close it. Why: ${f.exitReasons.join("; ")}`);
  if (f.levelBroken) o.push(`The level I gave you is broken: a 15m candle closed ${L ? "below" : "above"} ${px(f.levelBroken)}`);
  if (f.levelsBroken && !f.exitReasons?.length) o.push(`${f.levelsBroken} of the levels I gave you have broken. It becomes Get out at ${BREAK_OUT}% down`);
  const b = f.btc, r = f.rs;
  o.push(`Bitcoin ${px(b.price)}: ${pc(b.ch15)} in 15m, ${pc(b.ch1h)} in 1h. ${{ own: "Barely affecting this trade", bitcoin: "Driving this trade", mixed: "Partly affecting this trade", unknown: "Link not clear yet" }[b.driver as string]}`);
  o.push(`Relative strength ${r.verdict}: on Bitcoin's ${L ? "red" : "green"} candles (${pc(r.btcBad)}) it moved ${pc(r.coinBad)}`);
  const t = f.trend, w: Dict = { with: "with you", flat: "flat", against: "against you" };
  o.push(`Trend: 15m ${w[t.m15]}, 1h ${w[t.h1]}, 4h ${w[t.h4]}. RSI 1h ${t.rsi1h.toFixed(0)}${t.stretched1h ? ", stretched" : ""}`);
  const q = f.stretch, side = (x: number) => `${Math.abs(x).toFixed(1)}% ${(x >= 0) === L ? "above" : "below"} the 15m midline`;
  if (q.late) o.push(`Late entry: you got in ${side(q.entryAbove)}. A pullback to it would hurt`);
  else if (q.hot === 2) o.push(`Overheated: price is ${side(q.nowAbove)}. Expect bigger swings`);
  const v = f.flow, bits = [`Volume ${f.volume.rel.toFixed(1)}x normal`];
  if (v.oi1h != null) bits.push(`open interest ${pc(v.oi1h)} in 1h`);
  if (v.delta != null) bits.push(`${v.delta >= 0 ? "buyers" : "sellers"} ahead by ${Math.abs(v.delta).toFixed(0)}% over the last ${v.deltaMins.toFixed(0)} min`);
  o.push(bits.join(", "));
  if (f.volume.climax) o.push("Blow off volume candle on the 15m"); else if (f.volume.weakPush) o.push(`Last ${L ? "high" : "low"} came on weaker volume`);
  if (f.candles.length) o.push(`Candles: ${f.candles.join(", ").replaceAll("high", L ? "high" : "low")}`);
  if (f.heat?.below && f.heat?.above) o.push(`Bitcoin liquidations (my estimate): longs near ${px(f.heat.below.price)}, shorts near ${px(f.heat.above.price)}`);
  o.push(f.broken15 ? `Turn confirmed on the 15m. It needs to get back ${L ? "above" : "below"} ${px(f.lastSwing)} to cancel that` : f.levelBroken ? `Next level that matters: ${px(f.turnLevel)}` : `What would change my mind: a 15m close ${L ? "below" : "above"} ${px(f.turnLevel)}`);
  return o.join("\n");
}

// The helpers' scoreboard, shown by /overwatch.
const HELPERS: [string, string, number][] = [["Bitcoin", "bitcoin", 2], ["Strength", "strength", 2], ["Structure", "structure", 3], ["Trend", "trend", 2], ["1h and 4h", "higher", 2], ["Candles", "candles", 1], ["Volume and flow", "volume", 1], ["Grid", "grid", 2], ["Overheated", "stretched", 4]];
export const board = (v: Dict) => "Helpers (0 = no worry): " + HELPERS.map(([n, k, m]) => `${n} ${v[k]}/${m}`).join(", ");

// When the money can't be read, the last read stays up, marked as old. It never turns Healthy by itself.
export const OLD = "NOT WATCHING right now. The figures and view below are old.\n";
export const holdOld = (text: string) => (text.startsWith(OLD) ? text : OLD + text);
