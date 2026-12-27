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
export type Purse = Record<string, { peak: number; worst: number; last: number; name?: string; gave?: boolean; flip?: boolean; gone?: number }>;
export function purses(bots: Dict[], fresh: Dict | null, manual: Dict | null): { id: string; name: string; pct: number }[] {
  const out = bots.filter((b) => !b.closed && !b.error && b.detail?.pnl_per != null).map((b) => ({ id: `grid:${b.bot_id}`, name: `Your ${String(b.symbol).replace("USDT", "")} ${b.side} bot`, pct: 100 * Number(b.detail.pnl_per) }));
  if (fresh?.invested) out.push({ id: String(fresh.id), name: manual ? `Your ${String(manual.symbol).replace("USDT", "")} ${manual.side} bot` : "The new bot you haven't named yet", pct: 100 * (fresh.equity / fresh.invested - 1) });
  return out.filter((p) => Number.isFinite(p.pct));
}
// readable: did Bybit answer this minute? known: when the bots we have a Bot ID for were opened.
export function guard(prev: Purse, now: { id: string; name: string; pct: number }[], readable = true, known: number[] = []): { alerts: Alert[]; purse: Purse } {
  const alerts: Alert[] = [], purse: Purse = {};
  for (const p of now) {
    const was = prev[p.id] ?? { peak: 0, worst: 0, last: 0 };
    // Two minutes in a row, so one odd reading while money moves can't raise a false alarm.
    const m = purse[p.id] = { peak: Math.max(was.peak, Math.min(was.last, p.pct)), worst: Math.min(was.worst, Math.max(was.last, p.pct)), last: p.pct, name: p.name, gave: was.gave, flip: was.flip };
    const hit = STEPS.filter((s) => m.worst <= -s), top = hit.at(-1);
    for (const s of hit) alerts.push({ key: `loss:${p.id}:${s}`, kind: "guard", silent: s !== top, text: s >= MAX_LOSS
      ? `GET OUT: ${p.name} is down ${Math.abs(p.pct).toFixed(1)}%. That is past your own ${MAX_LOSS}% limit. My view: close it. I can't close it for you`
      : `${p.name} is down ${Math.abs(p.pct).toFixed(1)}%. Your limit is ${MAX_LOSS}%` });
    if (m.peak >= 5 && p.pct <= 0) m.flip = true; else if (m.peak >= 5 && p.pct <= m.peak / 2) m.gave = true;   // said once per bot, never again
    if (m.gave) alerts.push({ key: `gave:${p.id}`, kind: "guard", text: `${p.name} has given back half its profit: it was up ${m.peak.toFixed(1)}%, now ${p.pct.toFixed(1)}%` });
    if (m.flip) alerts.push({ key: `flip:${p.id}`, kind: "guard", text: `${p.name} was up ${m.peak.toFixed(1)}% and is now losing (${p.pct.toFixed(1)}%)` });
  }
  // A bot he named by coin has no "closed" signal of its own: its money simply leaves.
  for (const [id, m] of Object.entries(prev)) if (!id.startsWith("_") && !purse[id]) {
    if (!readable) { purse[id] = m; continue; }
    if (id.startsWith("grid:") || known.some((t) => Math.abs(t - Number(id.split(":")[1])) < 90)) continue;
    if (!m.gone) { purse[id] = { ...m, gone: 1 }; continue; }
    alerts.push({ key: `gone:${id}`, kind: "guard", text: `${m.name ?? "Your bot"} has closed. I last saw it at ${m.last >= 0 ? "+" : ""}${m.last.toFixed(1)}%. I have stopped watching it` });
  }
  return { alerts, purse };
}
const ASK = "1. Set a stop: in Bybit tap TP/SL under the bot, Stop Loss 20%. 2. Tell me the coin: type it with the side, like BTC short. Or paste the Bot ID (bot Details page) and I can also see your range, stop and liquidation. Bybit does not tell me the coin, so I no longer guess";
export function evaluate(bots: Dict[], now: Date, extra: Dict = {}): Alert[] {
  const out: Alert[] = [], n = extra.fresh, days = extra.key_days_left;
  if (n) {
    const amt = n.invested ? `${Number(n.invested).toFixed(2)} USDT` : `about ${Number(n.equity).toFixed(0)} USDT`;
    out.push({ key: `new:${n.id}`, kind: "ask_coin", facts: n, text: `New grid bot spotted (${amt}). ${ASK}` });
    if (n.opened && now.getTime() / 1000 - n.opened > 900) out.push({ key: `new2:${n.id}`, kind: "ask_coin", facts: n, text: `I still can't watch your new bot (${amt}). ${ASK}` });
  }
  for (const d of [14, 3]) if (days != null && Number(days) <= d) out.push({ key: `apikey:${d}`, text: `Your Bybit API key for me runs out in ${days} days. After that I can't see your trades. Ask Claude to walk you through a new one` });
  for (const b of bots) {
    const t = `${b.symbol} ${b.side} grid`, id = b.bot_id;
    if (b.closed) { out.push({ key: `closed:${id}`, text: `${t} has closed on Bybit. I have stopped watching it` }); continue; }
    if (b.error) { out.push({ key: `err:${id}`, text: `Could not read ${b.symbol} bot: ${b.error}` }); continue; }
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

// Bybit has no "list my bots" call, but it shows the money moving into one. Money sitting in
// grid bots that no known bot explains = a bot he just opened and we aren't watching yet.
export function findNew(overview: Dict, history: Dict[], bots: Dict[]): Dict | null {
  const acct = (overview.list ?? []).find((x: Dict) => x.accountType === "TradingBot");
  const usdt = (acct?.categories ?? []).flatMap((c: Dict) => c.coinDetail ?? []).filter((c: Dict) => c.coin === "USDT").reduce((a: number, c: Dict) => a + Number(c.equity || 0), 0);
  const mine = bots.filter((b) => !b.closed && !b.error), known = mine.reduce((a, b) => a + Number(b.detail?.equity || 0), 0);
  if (bots.some((b) => b.error)) return null;                    // can't tell while one is unreadable
  const equity = usdt - known;
  if (equity < 10 || equity < 0.1 * usdt) return null;
  const seen = bots.map((b) => Number(b.detail?.create_time || 0) / 1000).filter(Boolean);
  const opens = history.filter((h) => /TransferToTradingBot/i.test(h.description ?? "") && !seen.some((t) => Math.abs(t - Number(h.createTime)) < 90))
    .sort((a, b) => Number(b.createTime) - Number(a.createTime));
  const o = opens.find((h) => equity > 0.2 * Number(h.txnAmt) && equity < 5 * Number(h.txnAmt)) ?? null;
  return { id: `open:${o ? o.createTime : "unknown"}`, equity, invested: o ? Number(o.txnAmt) : null, opened: o ? Number(o.createTime) : null };
}

export async function snapshot(watch: Dict[], key: string, secret: string, f = fetch): Promise<Dict> {
  const info = await call("GET", "/v5/user/query-api", {}, key, secret, f);
  assertReadOnly(info);
  const wallet = await call("GET", "/v5/account/wallet-balance", { accountType: "UNIFIED" }, key, secret, f);
  const pos = await call("GET", "/v5/position/list", { category: "linear", settleCoin: "USDT", limit: 200 }, key, secret, f);
  const bots: Dict[] = [];
  for (const w of watch) {
    const base = { ...w, price_above: w.price_above == null ? null : Number(w.price_above), price_below: w.price_below == null ? null : Number(w.price_below), max_hours: Number(w.max_hours), max_funding_pct_hr: Number(w.max_funding_pct_hr) };
    try {
      const r = await call("POST", "/v5/fgridbot/detail", { bot_id: String(w.bot_id) }, key, secret, f);
      if (r.status_code) throw new Error(`status ${r.status_code}: ${r.debug_msg ?? ""}`);
      const g = r.detail ?? r;
      const symbol = String(g.symbol || w.symbol);
      const side = sideOf(g);
      if (/COMPLETED|CLOSED|CANCEL/i.test(String(g.status ?? ""))) { bots.push({ ...base, symbol, side, closed: true, detail: g }); continue; }
      const tk = (await call("GET", "/v5/market/tickers", { category: "linear", symbol }, key, secret, f)).list?.[0] ?? {};
      // No level given? Warn at the edges of the grid itself.
      base.price_above ??= Number(g.max_price) || null; base.price_below ??= Number(g.min_price) || null;
      bots.push({ ...base, symbol, opened_ms: Number(g.create_time || 0), detail: g, side, mark: Number(g.mark_price || tk.markPrice || 0), liq: Number(g.liquidation_price || 0),
        funding_cost_pct_hr: fundingCostPerHour(side, Number(tk.fundingRate || 0), Number(tk.fundingIntervalHour || 8)) });
    } catch (e) { bots.push({ ...base, error: (e as Error).message }); }
  }
  let fresh: Dict | null = null, scan = "ok";
  try {                                                          // a problem here must not blind the rest
    const o = await call("GET", "/v5/asset/asset-overview", { accountType: "TradingBot" }, key, secret, f);
    const h = await call("GET", "/v5/asset/fundinghistory", { limit: 20 }, key, secret, f);
    fresh = findNew(o, h.list ?? [], bots);
  } catch (e) { scan = (e as Error).message; }
  return { key_days_left: info.deadlineDay ?? null, fresh, scan, wallet: wallet.list?.[0] ?? {}, positions: (pos.list ?? []).filter((p: Dict) => Number(p.size) > 0), bots };
}
