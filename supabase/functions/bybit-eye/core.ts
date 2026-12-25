// Read only Bybit client and alert rules. No order, close, transfer or withdrawal code.
export const GET_PATHS = new Set([
  "/v5/user/query-api", "/v5/account/wallet-balance",
  "/v5/position/list", "/v5/market/tickers",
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

export function evaluate(bots: Dict[], now: Date): { key: string; text: string }[] {
  const out: { key: string; text: string }[] = [];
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

export async function snapshot(watch: Dict[], key: string, secret: string, f = fetch): Promise<Dict> {
  assertReadOnly(await call("GET", "/v5/user/query-api", {}, key, secret, f));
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
      bots.push({ ...base, symbol, opened_ms: Number(g.create_time || 0), detail: g, side, mark: Number(g.mark_price || tk.markPrice || 0), liq: Number(g.liquidation_price || 0),
        funding_cost_pct_hr: fundingCostPerHour(side, Number(tk.fundingRate || 0), Number(tk.fundingIntervalHour || 8)) });
    } catch (e) { bots.push({ ...base, error: (e as Error).message }); }
  }
  return { wallet: wallet.list?.[0] ?? {}, positions: (pos.list ?? []).filter((p: Dict) => Number(p.size) > 0), bots };
}
