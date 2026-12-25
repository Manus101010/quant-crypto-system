// Runs every minute from pg_cron. Saves a read only snapshot and queues new alerts
// in bybit_alerts, which the scanner's monitor sends to its Telegram chat.
// Secrets: BYBIT_API_KEY, BYBIT_API_SECRET, and optionally TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
import { evaluate, snapshot } from "./core.ts";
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
async function telegram(text: string): Promise<boolean> {
  if (!env("TELEGRAM_BOT_TOKEN") || !env("TELEGRAM_CHAT_ID")) return false;
  const r = await fetch(`https://api.telegram.org/bot${env("TELEGRAM_BOT_TOKEN")}/sendMessage`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: env("TELEGRAM_CHAT_ID"), text }),
  });
  return r.ok;
}

Deno.serve(async (req) => {
  if (!(await allowed(req.headers.get("x-watch-secret") ?? ""))) return new Response("no", { status: 401 });
  const now = new Date();
  try {
    const [state] = await db("bybit_state?id=eq.1&select=active_alerts,error_since");
    const prev = new Set<string>(state?.active_alerts ?? []);
    let snap = null, error: string | null = null, errorSince: string | null = null, alerts: { key: string; text: string }[];
    try {
      snap = await snapshot(await db("bybit_watch?active=eq.true"), env("BYBIT_API_KEY"), env("BYBIT_API_SECRET"));
      alerts = evaluate(snap.bots, now);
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
      if (!prev.has(a.key)) await db("bybit_alerts", "POST", { key: a.key, text: a.text, delivered_at: (await telegram(a.text)) ? now.toISOString() : null });
      active.add(a.key);
    }
    for (const b of snap?.bots ?? []) if (b.closed) await db(`bybit_watch?bot_id=eq.${encodeURIComponent(b.bot_id)}`, "PATCH", { active: false });
    await db("bybit_state?id=eq.1", "PATCH", { ...(snap ? { snapshot: snap } : {}), error, error_since: errorSince, active_alerts: [...active], updated_at: now.toISOString() });
    return Response.json({ ok: !error });
  } catch (_) { return Response.json({ ok: false }, { status: 500 }); }
});
