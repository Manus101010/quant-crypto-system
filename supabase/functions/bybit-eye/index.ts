// Runs every minute from pg_cron. Saves a read only snapshot and queues new alerts
// in bybit_alerts, which the scanner's monitor sends to its Telegram chat.
// Secrets: BYBIT_API_KEY, BYBIT_API_SECRET.
import { type Alert, evaluate, snapshot, watch } from "./core.ts";
const env = (k: string) => Deno.env.get(k) ?? "";

async function db(path: string, method = "GET", body?: unknown) {
  const k = env("SUPABASE_SERVICE_ROLE_KEY");
  const r = await fetch(`${env("SUPABASE_URL")}/rest/v1/${path}`, {
    method, headers: { apikey: k, Authorization: `Bearer ${k}`, "Content-Type": "application/json", Prefer: "return=minimal" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`database HTTP ${r.status}`);
  return method === "GET" ? await r.json() : null;
}
// The caller's password lives in the database vault, generated there; nobody types it.
async function allowed(given: string): Promise<boolean> {
  if (!given) return false;
  const k = env("SUPABASE_SERVICE_ROLE_KEY");
  const r = await fetch(`${env("SUPABASE_URL")}/rest/v1/rpc/bybit_eye_check`, {
    method: "POST", headers: { apikey: k, Authorization: `Bearer ${k}`, "Content-Type": "application/json" },
    body: JSON.stringify({ given }),
  });
  return r.ok && (await r.json()) === true;
}
// Safety net: if the scanner hasn't sent a message within 5 minutes, send it from here.
// Only works once the Telegram details are saved in the vault (telegram_backup_get returns null until then).
async function backup(now: Date) {
  try {
    const old = await db(`bybit_alerts?delivered_at=is.null&created_at=lt.${new Date(now.getTime() - 300000).toISOString()}&created_at=gt.${new Date(now.getTime() - 3600000).toISOString()}&order=id&limit=10`);
    if (!old.length) return;
    const k = env("SUPABASE_SERVICE_ROLE_KEY");
    const r = await fetch(`${env("SUPABASE_URL")}/rest/v1/rpc/telegram_backup_get`, { method: "POST", headers: { apikey: k, Authorization: `Bearer ${k}`, "Content-Type": "application/json" }, body: "{}" });
    const t = r.ok ? await r.json() : null;
    if (!t?.token || !t?.chat) return;
    const newest = new Map<string, any>(old.map((a: any) => [a.key, a]));
    const sent = await fetch(`https://api.telegram.org/bot${t.token}/sendMessage`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: t.chat, text: "(Backup sender: the scanner is not responding)\n\n" + [...newest.values()].map((a) => a.text).join("\n\n").slice(0, 3500) }) });
    if (sent.ok) await db(`bybit_alerts?id=in.(${old.map((a: any) => a.id).join(",")})`, "PATCH", { delivered_at: now.toISOString() });
  } catch (_) { /* never let the safety net break the watcher */ }
}

Deno.serve(async (req) => {
  if (!(await allowed(req.headers.get("x-watch-secret") ?? ""))) return new Response("no", { status: 401 });
  const now = new Date();
  try {
    const [state] = await db("bybit_state?id=eq.1&select=active_alerts,error_since,purse");
    const prev = new Set<string>(state?.active_alerts ?? []);
    let purse = state?.purse ?? {}, snap = null, error: string | null = null, errorSince: string | null = null, alerts: Alert[];
    try {
      snap = await snapshot(await db("bybit_watch?active=eq.true"), env("BYBIT_API_KEY"), env("BYBIT_API_SECRET"), fetch, purse);
      const answered = snap.fresh && !snap.fresh.unsure ? await db(`overwatch_manual?open_id=eq.${encodeURIComponent(snap.fresh.id)}`) : [];
      snap.manual = answered[0] ?? null;
      alerts = evaluate(snap.bots, now, answered.length ? { ...snap, fresh: null } : snap);
      const held = await db("overwatch_state?state=eq.GET%20OUT&select=trade_id").catch(() => []);
      const w = watch(purse, snap, Math.floor(now.getTime() / 1000), held.map((r: any) => r.trade_id));
      purse = w.purse; alerts.push(...w.alerts); snap.blind = w.blind; delete snap.pot;
    } catch (e) {
      error = (e as Error).message;
      errorSince = state?.error_since ?? now.toISOString();
      // Brief hiccups stay quiet: only speak up after 10 minutes blind.
      alerts = now.getTime() - new Date(errorSince as string).getTime() < 600000 ? [] : [{ key: "down", text: `Bybit watcher cannot read your account: ${error}` }];
    }
    // While blind, keep earlier alerts as active so they don't repeat on recovery.
    const active = error ? new Set(prev) : new Set<string>();
    for (const a of alerts) {
      // New alert: queue it for the scanner chat (or mark it delivered if sent from here).
      if (!prev.has(a.key) && !a.silent) await db("bybit_alerts", "POST", { key: a.key, text: a.text, kind: a.kind ?? null, facts: a.facts ?? null });
      active.add(a.key);
    }
    await backup(now);
    for (const b of snap?.bots ?? []) if (b.closed) await db(`bybit_watch?bot_id=eq.${encodeURIComponent(b.bot_id)}`, "PATCH", { active: false });
    await db("bybit_state?id=eq.1", "PATCH", { ...(snap ? { snapshot: snap } : {}), error, error_since: errorSince, active_alerts: [...active], purse, updated_at: now.toISOString() });
    return Response.json({ ok: !error });
  } catch (_) { return Response.json({ ok: false }, { status: 500 }); }
});
