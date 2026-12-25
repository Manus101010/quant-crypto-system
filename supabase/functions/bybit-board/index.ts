// On request from the scanner (rpc refresh_bybit_board): read Bybit's movers and their
// candles, and save them in bybit_board. Public market data only, no key, no account.
import { candles, coins, pick, pool } from "./core.ts";
const env = (k: string) => Deno.env.get(k) ?? "";
type Dict = Record<string, any>;
const key = env("SUPABASE_SERVICE_ROLE_KEY"), H = { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json" };
const rest = (path: string, body: unknown, prefer = "return=minimal") => fetch(`${env("SUPABASE_URL")}/rest/v1/${path}`, { method: "POST", headers: { ...H, Prefer: prefer }, body: JSON.stringify(body) });
// Bybit sometimes says "too many visits" on shared addresses: wait longer each time and swap address.
async function pub(path: string, q: Dict, tries = 4): Promise<any[]> {
  try {
    const r = await fetch(`https://${tries % 2 ? "api.bytick.com" : "api.bybit.com"}/v5/market/${path}?${new URLSearchParams({ category: "linear", ...q })}`, { signal: AbortSignal.timeout(8000) });
    const d = await r.json(); if (d.retCode !== 0) throw new Error(`${path} ${d.retCode}: ${d.retMsg}`); return d.result.list;
  } catch (e) { if (tries <= 1) throw e; await new Promise((k) => setTimeout(k, (5 - tries) * 1000 + Math.random() * 500)); return pub(path, q, tries - 1); }
}
Deno.serve(async (req) => {
  const ok = await rest("rpc/bybit_eye_check", { given: req.headers.get("x-watch-secret") ?? "" });
  if (!ok.ok || (await ok.json()) !== true) return new Response("no", { status: 401 });
  const save = (row: Dict) => rest("bybit_board?on_conflict=id", { id: 1, updated_at: new Date().toISOString(), ...row }, "resolution=merge-duplicates,return=minimal");
  try {
    const [tickers, instruments] = await Promise.all([pub("tickers", {}), pub("instruments-info", { limit: "1000" })]);
    const { seen, rows } = pick(tickers, coins(instruments), 20);
    let failed = 0;
    const filled = await pool(rows, 6, async (r) => {
      try {
        const [h1, h4] = await Promise.all([pub("kline", { symbol: r.symbol, interval: "60", limit: "120" }), pub("kline", { symbol: r.symbol, interval: "240", limit: "60" })]);
        return { ...r, h1: candles(h1), h4: candles(h4) };
      } catch (_) { failed++; return { ...r, h1: null, h4: null }; }
    });
    if (!rows.length || failed > rows.length / 2) throw new Error(`only ${rows.length - failed} of ${rows.length} coins loaded`);
    const s = await save({ data: { seen, failed, rows: filled }, data_at: new Date().toISOString(), error: null });
    if (!s.ok) throw new Error(`database HTTP ${s.status}`);
    return Response.json({ ok: true, seen, rows: rows.length, failed });
  } catch (e) {
    const error = (e as Error).message.slice(0, 200);
    await save({ error });                       // merge keeps the last good data, with its age in data_at
    return Response.json({ ok: false, error }, { status: 500 });
  }
});
