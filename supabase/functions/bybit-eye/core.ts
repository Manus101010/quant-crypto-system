// Read only Bybit client and alert rules. No order, close, transfer or withdrawal code.
export const GET_PATHS = new Set([
  "/v5/user/query-api", "/v5/account/wallet-balance",
  "/v5/position/list", "/v5/market/tickers",
  "/v5/asset/asset-overview", "/v5/asset/fundinghistory",
]);
// Bybit offers this query only as a POST. Nothing else may be POSTed.
export const POST_PATHS = new Set(["/v5/fgridbot/detail"]);
const BASE = "https://api.bybit.com";
const RECV = "5000";
type Dict = Record<string, any>;

export async function sign(secret: string, msg: string): Promise<string> {
  const e = new TextEncoder();
  const k = await crypto.subtle.importKey("raw", e.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const b = new Uint8Array(await crypto.subtle.sign("HMAC", k, e.encode(msg)));
  return [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
}

export async function call(method: "GET" | "POST", path: string, params: Dict, key: string, secret: string, f = fetch): Promise<Dict> {
  if (!(method === "GET" ? GET_PATHS : POST_PATHS).has(path)) throw new Error(`refused ${method} ${path}: read only client`);
  const payload = method === "GET" ? new URLSearchParams(params).toString() : JSON.stringify(params);
  const ts = String(Date.now());
  const r = await f(BASE + path + (method === "GET" && payload ? `?${payload}` : ""), {
    method,
    headers: {
      "X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": RECV,
      "X-BAPI-SIGN": await sign(secret, ts + key + RECV + payload), "Content-Type": "application/json",
    },
    body: method === "POST" ? payload : undefined,
  });
  if (r.status !== 200) throw new Error(`HTTP ${r.status} from ${path}${r.status === 403 ? " (region block)" : ""}`);
  const d = await r.json();
  if (d.retCode !== 0) throw new Error(`${path} retCode ${d.retCode}: ${d.retMsg}`);
  return d.result ?? {};
}

// Fails closed: anything other than an explicit readOnly 1 is refused.
export function assertReadOnly(info: Dict): void {
  if (Number(info?.readOnly) !== 1) throw new Error("API key is not Read-Only. Delete it and create a Read-Only key.");
}

export function sideOf(g: Dict): "short" | "long" {
  const m = String(g.grid_mode ?? "").toUpperCase();
  if (m.includes("SHORT")) return "short";
  if (m.includes("LONG")) return "long";
  return Number(g.current_position) < 0 ? "short" : "long";
}

// Positive = this side PAYS that % per hour. Negative funding means shorts pay longs.
export function fundingCostPerHour(side: string, rate: number, intervalHours: number): number {
  return ((side === "short" ? -rate : rate) * 100) / (intervalHours || 8);
}

export type Alert = { key: string; text: string; kind?: string; facts?: Dict; silent?: boolean };

// Watches the money in every open bot from its first minute, named or not (26 Dec 2026: a bot
// he had not named yet lost a third of its money overnight and nothing was said).
export const MAX_LOSS = 25;                       // his own rule: a trade may lose at most 25%
const STEPS = [10, 15, 20, 25, 35, 45, 55, 65, 75, 85];
export type Purse = Record<string, any>;           // one entry per bot, plus "_pot" (see unnamed)
type Now = { id: string; name: string; pct: number; opened?: number; trail?: number; trailAt?: number };
// Best profit warnings. A new one needs a best this many points higher than the one last warned about.
export const AGAIN = 5;
// Suggest a Trailing Stop once a bot has been TRAIL_AT % up, unless it has already slid under TRAIL_MIN.
// A guess from very few trades: change the numbers here and nowhere else.
export const TRAIL_AT = 12, TRAIL_PCT = 7, TRAIL_MIN = TRAIL_AT - 3;
const signed = (x: number) => `${x >= 0 ? "+" : ""}${x.toFixed(1)}%`;
// Bybit's exit level is in money; this is the profit or loss on the bot when it gets there.
function trailing(d: Dict): { trail?: number; trailAt?: number } {
  const per = Number(d.trailing_stop_per || 0), eq = Number(d.equity || 0), exit = Number(d.trailing_stop_exit_equity || 0);
  return per ? { trail: 100 * per, trailAt: exit && eq ? 100 * ((1 + Number(d.pnl_per)) * exit / eq - 1) : undefined } : {};
}
export function purses(bots: Dict[], fresh: Dict | null, manual: Dict | null): Now[] {
  const out: Now[] = bots.filter((b) => !b.closed && !b.error && b.detail?.pnl_per != null).map((b) => ({ id: `grid:${b.bot_id}`, name: `Your ${String(b.symbol).replace("USDT", "")} ${b.side} bot`, pct: 100 * Number(b.detail.pnl_per), opened: Number(b.detail.create_time || 0) / 1000, ...trailing(b.detail) }));
  if (fresh?.invested && !fresh.unsure) out.push({ id: String(fresh.id), name: manual ? `Your ${String(manual.symbol).replace("USDT", "")} ${manual.side} bot` : "The new bot you haven't named yet", pct: 100 * (fresh.equity / fresh.invested - 1) });
  return out.filter((p) => Number.isFinite(p.pct));
}
function warnings(id: string, m: Dict, pct: number): Alert[] {
  const out: Alert[] = [], hit = STEPS.filter((s) => m.worst <= -s), top = hit.at(-1);
  for (const s of hit) out.push({ key: `loss:${id}:${s}`, kind: "guard", silent: s !== top, text: s >= MAX_LOSS
    ? `GET OUT: ${m.name} is down ${Math.abs(pct).toFixed(1)}%. That is past your own ${MAX_LOSS}% limit. My view: close it. I can't close it for you`
    : `${m.name} is down ${Math.abs(pct).toFixed(1)}%. Your limit is ${MAX_LOSS}%` });
  // The first of each keeps its plain key; a later one gets a number, so it is sent as new.
  const nth = (k: string, n: number) => `${k}:${id}${n > 1 ? `:${n}` : ""}`;
  if (m.gave) out.push({ key: nth("gave", m.gaves), kind: "guard", text: m.gaves > 1 ? `${m.name} has given back half its profit again: best so far ${m.peak.toFixed(1)}%, now ${pct.toFixed(1)}%` : `${m.name} has given back half its profit: it was up ${m.peak.toFixed(1)}%, now ${pct.toFixed(1)}%` });
  if (m.flip) out.push({ key: nth("flip", m.flips), kind: "guard", text: `${m.name} was up ${m.peak.toFixed(1)}% and is now losing (${pct.toFixed(1)}%)` });
  if (m.tip) out.push({ key: `trail:${id}`, kind: "guard", text: `${m.name} is up ${pct.toFixed(1)}%. Lock some in: in Bybit go to All Trading Bots, tap Trailing Stop under the bot and set ${TRAIL_PCT}%. Switch it on early, it does not remember an earlier high. Switched on now it would close at about ${signed((100 + pct) * (1 - TRAIL_PCT / 100) - 100)} if it turns, and that rises with each new high. A fast move can fill lower. It does not replace your Stop Loss. ${TRAIL_PCT}% is my guess from very few trades${id.startsWith("grid:") ? "" : ". If it is already on, ignore this: I can't see it without a Bot ID"}` });
  if (m.on) out.push({ key: `trailon:${id}`, kind: "guard", text: `I can see the ${m.on.trail}% Trailing Stop on ${m.name.replace(/^(Your|The)/, (w: string) => w.toLowerCase())}.${m.on.at != null ? ` It would close the bot at about ${signed(m.on.at)} now, and that rises with each new high` : ""}` });
  return out;
}
// readable: can we tell this minute which bots without a Bot ID are open? at: the time in seconds.
export function guard(prev: Purse, now: Now[], readable = true, known: number[] = [], at = 0): { alerts: Alert[]; purse: Purse } {
  const alerts: Alert[] = [], purse: Purse = {}, moved = new Set<string>();
  const same = (id: string, t?: number) => id.startsWith("open:") && !!t && Math.abs(t - Number(id.split(":")[1])) < 90;
  for (const p of now) {
    // A pasted Bot ID takes over what was known about that bot, so nothing is said twice.
    const old = prev[p.id] ? undefined : Object.keys(prev).find((id) => p.id.startsWith("grid:") && same(id, p.opened));
    const was = prev[p.id] ?? (old ? prev[old] : { peak: 0, worst: 0, last: 0 });
    if (old) moved.add(old);
    // Two minutes in a row, so one odd reading while money moves can't raise a false alarm.
    const m: Dict = purse[p.id] = { peak: Math.max(was.peak, Math.min(was.last, p.pct)), worst: Math.min(was.worst, Math.max(was.last, p.pct)), last: p.pct, name: p.name, ...(at ? { at } : {}) };
    // gave and flip hold the best profit at the last warning. Saved as true before 28 Dec.
    for (const k of ["gave", "flip"]) if (was[k]) { m[k] = was[k] === true ? was.peak : was[k]; m[`${k}s`] = was[`${k}s`] ?? 1; }
    const due = (k: string) => m.peak >= 5 && (!m[k] || m.peak >= m[k] + AGAIN);
    const fire = (k: string) => { m[k] = m.peak; m[`${k}s`] = (m[`${k}s`] ?? 0) + 1; };
    if (p.pct <= 0) { if (due("flip")) fire("flip"); } else if (p.pct <= m.peak / 2 && due("gave")) fire("gave");
    if (was.tip) m.tip = was.tip; else if (!p.trail && m.peak >= TRAIL_AT && p.pct >= TRAIL_MIN) m.tip = true;
    if (was.on) m.on = was.on; else if (p.trail) m.on = { trail: Number(p.trail.toFixed(2)), ...(p.trailAt != null ? { at: p.trailAt } : {}) };
    const said = new Set(old ? warnings(p.id, { ...was, name: p.name }, was.last).map((a) => a.key) : []);
    alerts.push(...warnings(p.id, m, p.pct).map((a) => (said.has(a.key) ? { ...a, silent: true } : a)));
  }
  // A bot he named by coin has no "closed" signal of its own: its money simply leaves.
  for (const [id, m] of Object.entries(prev)) if (!id.startsWith("_") && !purse[id] && !moved.has(id)) {
    const keep = () => { purse[id] = m; alerts.push(...warnings(id, m, m.last).map((a) => ({ ...a, silent: true }))); };   // the warning level stays
    if (!readable) { keep(); continue; }
    if (id.startsWith("grid:") || known.some((t) => same(id, t))) continue;
    if (!m.gone) { keep(); purse[id] = { ...m, gone: 1 }; continue; }
    alerts.push({ key: `gone:${id}`, kind: "guard", text: `${m.name ?? "Your bot"} has closed. I last saw it at ${m.last >= 0 ? "+" : ""}${m.last.toFixed(1)}%. I have stopped watching it` });
  }
  return { alerts, purse };
}

// Say clearly when a bot is not being watched, and never guess its P&L.
export type Blind = { key: string; name: string; why: string; fix: string; pct?: number; at?: number; of?: string; getOut?: boolean; trades: string[] };
const URGENT = -10, SOON = 900, LATER = 3600;
const ago = (s: number) => { const m = Math.max(1, Math.round(s / 60)); return m < 60 ? `${m} minute${m === 1 ? "" : "s"}` : `${Math.floor(m / 60)}h ${m % 60}m`; };
export function blindness(prev: Dict, list: Blind[], now: number, there: (key: string) => boolean = () => true): { alerts: Alert[]; blind: Dict } {
  const alerts: Alert[] = [], blind: Dict = {};
  for (const b of list) {
    const was = prev[b.key], e = blind[b.key] = { n: (was?.n ?? 0) + 1, told: was?.told ?? 0, name: b.name, ok: 0 };
    const urgent = b.pct != null && b.pct <= URGENT;
    if (e.n < 2 || (e.told && now - e.told < (urgent ? SOON : LATER) - 30)) continue;     // one odd minute says nothing
    e.told = now;
    const read = b.pct == null ? "" : ` Last read${b.of ? ` of ${b.of}:` : ""} ${Math.abs(b.pct).toFixed(1)}% ${b.pct < 0 ? "down" : "up"}${b.at ? `, ${ago(now - b.at)} ago` : ""}.`;
    alerts.push({ key: `blind:${b.key}:${now}`, kind: "guard", text: `NOT WATCHING ${b.name}. ${b.why} No loss warnings on this.${read}${b.getOut ? " I had said Get out before I lost the figure. That still stands." : ""}${urgent ? " Check it in Bybit now." : ""} ${b.fix}` });
  }
  for (const [key, was] of Object.entries(prev)) if (!blind[key] && was.told) {
    if (!was.ok) blind[key] = { ...was, n: 0, ok: 1 };                              // two good minutes before saying so
    else if (there(key)) alerts.push({ key: `again:${key}:${now}`, kind: "guard", text: `Watching ${was.name} again.` });
    else if (key === "pot") alerts.push({ key: `over:${key}:${now}`, kind: "guard", text: "I no longer see any money in bots without a Bot ID, so I have stopped those reminders." });
  }                                          // a Bot ID he removed or that closed needs no message
  return { alerts, blind };
}

const PASTE = "To fix: paste the Bot ID of each one (Bybit, bot Details page).";
// Everything that happens to the money watch in one minute, from one snapshot.
export function watch(prev: Purse, snap: Dict, now: number, getOut: string[] = []): { alerts: Alert[]; purse: Purse; blind: Dict[] } {
  const bots: Dict[] = snap.bots, bad = bots.filter((b) => b.error && !b.closed), pot = snap.pot ?? prev._pot ?? {};
  const g = guard(prev, purses(bots, snap.fresh, snap.manual), snap.scan === "ok" && !bad.length && !snap.fresh?.unsure, bots.map((b) => Number(b.detail?.create_time || 0) / 1000), now);
  const list: Blind[] = [];
  for (const b of bad) {
    const was = g.purse[`grid:${b.bot_id}`], coin = String(b.symbol ?? "").replace("USDT", "");
    list.push({ key: `grid:${b.bot_id}`, name: was?.name ? was.name.replace("Your", "your") : coin ? `your ${coin} bot` : `the bot with ID ${b.bot_id}`, why: `Bybit won't show it to me (${String(b.error).slice(0, 80)}).`, pct: was?.last, at: was?.at, getOut: getOut.includes(`grid:${b.bot_id}`), trades: [`grid:${b.bot_id}`],
      fix: `If that Bot ID is wrong or the bot has closed, send /rmbot ${b.bot_id} and paste the right one.` });
  }
  const mine = Object.entries(g.purse).filter(([id]) => id.startsWith("open:")) as [string, Dict][];
  const unsure = snap.fresh?.unsure, hidden = bad.length > 0 && (mine.length > 0 || pot.lots > 0), failed = snap.scan !== "ok";
  if (unsure || hidden || failed) {
    const worst = [...mine].sort((a, b) => a[1].last - b[1].last)[0]?.[1];
    const one = !failed && !hidden && unsure === "amount" || mine.length === 1 && unsure !== "many" && unsure !== "which";
    const name = one && mine.length === 1 ? mine[0][1].name.replace(/^(Your|The)/, (w: string) => w.toLowerCase()) : failed ? "bots without a Bot ID" : unsure === "amount" ? "your new bot" : "your bots without a Bot ID";
    const why = failed ? "I can't read your Bybit money history, so I also can't spot new bots."
      : hidden ? "While I can't read one of your other bots, I can't work out what is in this money."
      : unsure === "many" ? "More than one is open and I can't tell whose money is whose."
      : unsure === "which" ? "One of them closed and I can't tell which, so I don't know what you put into what is left."
      : "I can see money in a bot but I can't tell what you put in.";
    list.push({ key: "pot", name, why, fix: failed ? "I'll tell you when I'm watching again." : hidden ? "Fix the unreadable Bot ID first." : unsure === "amount" ? PASTE.replace("the Bot ID of each one", "its Bot ID") : PASTE, pct: worst?.last, at: worst?.at,
      of: unsure === "many" || unsure === "which" ? worst?.name.replace(/^(Your|The)/, (w: string) => w.toLowerCase()) : undefined,
      getOut: mine.some(([id]) => getOut.includes(`bot:${id}`)), trades: mine.map(([id]) => `bot:${id}`) });
  }
  const b = blindness(prev._pot?.blind ?? {}, list, now, (key) => (key === "pot" ? !!snap.fresh : bots.some((x) => `grid:${x.bot_id}` === key && !x.closed)));
  g.purse._pot = { ...pot, blind: b.blind };
  return { alerts: [...g.alerts, ...b.alerts], purse: g.purse, blind: list.flatMap((x) => x.trades.map((trade) => ({ trade, pct: x.pct, at: x.at }))) };
}
const ASK = "1. Set a stop: in Bybit go to All Trading Bots, tap TP/SL under the bot, switch Stop Loss from USDT to %, enter 20. No price needed. 2. Tell me the coin: type it with the side, like BTC short. Or paste the Bot ID (bot Details page) and I can also see your range, stop and liquidation. Bybit does not tell me the coin, so I no longer guess";
export function evaluate(bots: Dict[], now: Date, extra: Dict = {}): Alert[] {
  const out: Alert[] = [], n = extra.fresh, days = extra.key_days_left;
  if (n && !n.unsure) {
    const amt = n.invested ? `${Number(n.invested).toFixed(2)} USDT` : `about ${Number(n.equity).toFixed(0)} USDT`;
    out.push({ key: `new:${n.id}`, kind: "ask_coin", facts: n, text: `New grid bot spotted (${amt}). ${ASK}` });
    if (n.opened && now.getTime() / 1000 - n.opened > 900) out.push({ key: `new2:${n.id}`, kind: "ask_coin", facts: n, text: `I still can't watch your new bot (${amt}). ${ASK}` });
  }
  for (const d of [14, 3]) if (days != null && Number(days) <= d) out.push({ key: `apikey:${d}`, text: `Your Bybit API key for me runs out in ${days} days. After that I can't see your trades. Ask Claude to walk you through a new one` });
  for (const b of bots) {
    const t = `${b.symbol} ${b.side} grid`, id = b.bot_id;
    if (b.closed) { out.push({ key: `closed:${id}`, text: `${t} has closed on Bybit. I have stopped watching it` }); continue; }
    if (b.error) continue;                                   // watch() says it is not being watched
    if (!(b.mark > 0)) { out.push({ key: `err:${id}`, text: `No price for ${t}` }); continue; }
    if (b.price_above != null && b.mark >= b.price_above) out.push({ key: `above:${id}:${b.price_above}`, text: `${t}: price ${b.mark} is at or above ${b.price_above}` });
    if (b.price_below != null && b.mark <= b.price_below) out.push({ key: `below:${id}:${b.price_below}`, text: `${t}: price ${b.mark} is at or below ${b.price_below}` });
    if (b.funding_cost_pct_hr >= b.max_funding_pct_hr) out.push({ key: `fund:${id}`, text: `${t}: you are paying ${b.funding_cost_pct_hr.toFixed(4)}% an hour in funding` });
    const hrs = (now.getTime() - (Number(b.opened_ms) || new Date(b.first_seen).getTime())) / 3.6e6;
    if (hrs >= b.max_hours) out.push({ key: `time:${id}`, text: `${t}: open for ${hrs.toFixed(1)} hours, limit ${b.max_hours}` });
    if (b.liq > 0 && (Math.abs(b.liq - b.mark) / b.mark) * 100 < 15) out.push({ key: `liq:${id}`, text: `${t}: liquidation ${b.liq} is under 15% away` });
  }
  return out;
}

// Bybit has no "list my bots" call, but it shows the money moving into and out of them. Money
// in grid bots that no known bot explains = a bot without a Bot ID. Its profit is only worked out
// when we are sure it is the only one: each move is kept and replayed in order, so closing one bot
// and opening the next a minute later counts as one.
export function unnamed(overview: Dict, history: Dict[], bots: Dict[], purse: Purse = {}, now = 0): { fresh: Dict | null; pot: Dict } {
  const acct = (overview.list ?? []).find((x: Dict) => x.accountType === "TradingBot");
  const usdt = (acct?.categories ?? []).flatMap((c: Dict) => c.coinDetail ?? []).filter((c: Dict) => c.coin === "USDT").reduce((a: number, c: Dict) => a + Number(c.equity || 0), 0);
  const bad = bots.some((b) => b.error && !b.closed);
  const equity = usdt - bots.filter((b) => !b.closed && !b.error).reduce((a, b) => a + Number(b.detail?.equity || 0), 0);
  const empty = !bad && (equity < 10 || equity < 0.1 * usdt);
  // First run after an update: start from the bot already being watched.
  const watched = Object.keys(purse).map((id) => Number(/^open:(\d+)$/.exec(id)?.[1] ?? 0)).filter(Boolean);
  const was: Dict = { since: watched.length ? Math.max(...watched) - 1 : 0, ...purse._pot };
  const closed: Dict = { ...(was.closed ?? {}) }, known: number[] = [];
  for (const b of bots) {
    const t = Number(b.detail?.create_time || 0) / 1000;
    if (t && b.closed) closed[t] ??= now; else if (t) known.push(t);
  }
  // While one is unreadable, remember it. A bot taken off with /rmbot counts as unnamed again.
  if (bad) known.push(...(was.known ?? []).filter((t: number) => !known.includes(t)));
  const moves = new Map<string, Dict>((was.moves ?? []).map((m: Dict) => [`${m.t}:${m.out}:${m.amt}`, m]));
  for (const h of history) {
    const out = /TransferOutTradingBot/i.test(h.description ?? "");
    if (!out && !/TransferToTradingBot/i.test(h.description ?? "")) continue;
    const m = { t: Number(h.createTime), out, amt: Number(h.txnAmt) };
    if (m.t > (was.since ?? 0)) moves.set(`${m.t}:${m.out}:${m.amt}`, m);
  }
  const order = [...moves.values()].sort((a, b) => a.t - b.t || Number(b.out) - Number(a.out));
  // Money that left because a bot with a Bot ID closed is not one of these.
  const theirs = new Set<Dict>();
  for (const seen of Object.values(closed) as number[]) {
    const m = order.filter((x) => x.out && !theirs.has(x) && x.t >= seen - 240 && x.t <= seen + 60).sort((a, b) => Math.abs(a.t - seen) - Math.abs(b.t - seen))[0];
    if (m) theirs.add(m);
  }
  for (const t of new Set([...known, ...Object.keys(closed).map(Number)])) {   // each explains one opening
    const m = order.filter((x) => !x.out && !theirs.has(x) && Math.abs(x.t - t) < 90).sort((a, b) => Math.abs(a.t - t) - Math.abs(b.t - t))[0];
    if (m) theirs.add(m);
  }
  let lots: Dict[] = [], gone = 0;                               // gone: one closed, can't tell which
  for (const m of order) {
    if (!m.out) { if (!theirs.has(m)) lots.push(m); }
    else if (!theirs.has(m) && lots.length) {
      if (lots.length === 1 && !gone) lots = []; else if (++gone >= lots.length) { lots = []; gone = 0; }
    }
  }
  const quiet = empty ? (was.quiet ?? 0) + 1 : 0, wipe = quiet >= 2, since = wipe ? Math.max(was.since ?? 0, now - 120) : was.since ?? 0;
  const pot = { since, quiet, known: known.slice(-30), closed: Object.fromEntries(Object.entries(closed).slice(-30)), moves: order.filter((m) => m.t > since).slice(-40), lots: empty ? 0 : lots.length, blind: was.blind ?? {} };
  if (empty || bad) return { fresh: null, pot };
  const o = lots.length === 1 && !gone ? lots[0] : null;
  if (o && equity > 0.2 * o.amt && equity < 5 * o.amt) return { fresh: { id: `open:${o.t}`, equity, invested: o.amt, opened: o.t }, pot };
  return { fresh: { id: "open:unsure", equity, invested: null, opened: null, unsure: gone ? "which" : lots.length > 1 ? "many" : "amount" }, pot };
}

export async function snapshot(rows: Dict[], key: string, secret: string, f = fetch, purse: Purse = {}): Promise<Dict> {
  const info = await call("GET", "/v5/user/query-api", {}, key, secret, f);
  assertReadOnly(info);
  const wallet = await call("GET", "/v5/account/wallet-balance", { accountType: "UNIFIED" }, key, secret, f);
  const pos = await call("GET", "/v5/position/list", { category: "linear", settleCoin: "USDT", limit: 200 }, key, secret, f);
  const bots: Dict[] = [];
  for (const w of rows) {
    const base = { ...w, price_above: w.price_above == null ? null : Number(w.price_above), price_below: w.price_below == null ? null : Number(w.price_below), max_hours: Number(w.max_hours), max_funding_pct_hr: Number(w.max_funding_pct_hr) };
    try {
      const r = await call("POST", "/v5/fgridbot/detail", { bot_id: String(w.bot_id) }, key, secret, f);
      if (r.status_code) throw new Error(`status ${r.status_code}: ${r.debug_msg ?? ""}`);
      const g = r.detail ?? r;
      const symbol = String(g.symbol || w.symbol);
      const side = sideOf(g);
      if (/COMPLETED|CLOSED|CANCEL/i.test(String(g.status ?? ""))) { bots.push({ ...base, symbol, side, closed: true, detail: g }); continue; }
      // Only funding comes from here, so a failure must not stop the loss warnings.
      const tk = (await call("GET", "/v5/market/tickers", { category: "linear", symbol }, key, secret, f).catch(() => ({} as Dict))).list?.[0] ?? {};
      // No level given? Warn at the edges of the grid itself.
      base.price_above ??= Number(g.max_price) || null; base.price_below ??= Number(g.min_price) || null;
      bots.push({ ...base, symbol, opened_ms: Number(g.create_time || 0), detail: g, side, mark: Number(g.mark_price || tk.markPrice || 0), liq: Number(g.liquidation_price || 0),
        funding_cost_pct_hr: fundingCostPerHour(side, Number(tk.fundingRate || 0), Number(tk.fundingIntervalHour || 8)) });
    } catch (e) { bots.push({ ...base, error: (e as Error).message }); }
  }
  let fresh: Dict | null = null, pot: Dict | null = null, scan = "ok";
  try {                                                          // a problem here must not blind the rest
    const o = await call("GET", "/v5/asset/asset-overview", { accountType: "TradingBot" }, key, secret, f);
    const h = await call("GET", "/v5/asset/fundinghistory", { limit: 20 }, key, secret, f);
    ({ fresh, pot } = unnamed(o, h.list ?? [], bots, purse, Math.floor(Date.now() / 1000)));
  } catch (e) { scan = (e as Error).message; }
  return { key_days_left: info.deadlineDay ?? null, fresh, pot, scan, wallet: wallet.list?.[0] ?? {}, positions: (pos.list ?? []).filter((p: Dict) => Number(p.size) > 0), bots };
}
