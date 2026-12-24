// Password page for the online dashboard.
import { checkPassword, clearCookie, getAuth, sessionCookie } from "../../shared/auth.mjs";

const page = (msg = "") => `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>tradebot: sign in</title>
<style>
  body{font:16px/1.4 system-ui,sans-serif;background:#0f1115;color:#e8e8ea;display:grid;place-items:center;min-height:100vh;margin:0}
  form{background:#181b22;padding:28px;border-radius:12px;width:min(340px,88vw);box-shadow:0 4px 24px #0006}
  h1{font-size:20px;margin:0 0 4px} p{margin:0 0 16px;color:#a0a3ab;font-size:14px}
  input{width:100%;box-sizing:border-box;padding:12px;border-radius:8px;border:1px solid #333a46;background:#0f1115;color:inherit;font-size:16px}
  button{margin-top:12px;width:100%;padding:12px;border:0;border-radius:8px;background:#3b82f6;color:#fff;font-size:16px;font-weight:600}
  .err{color:#f87171;margin:10px 0 0;font-size:14px}
</style></head><body>
<form method="post" action="/login">
  <h1>tradebot</h1><p>Paper trading dashboard. Enter your dashboard password.</p>
  <input type="password" name="password" autocomplete="current-password" autofocus required aria-label="Password">
  <button type="submit">Sign in</button>${msg ? `<p class="err">${msg}</p>` : ""}
</form></body></html>`;

const html = (body, status = 200, headers = {}) =>
  new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", ...headers } });

export default async (req) => {
  const url = new URL(req.url);
  if (url.pathname === "/logout") return new Response(null, { status: 302, headers: { location: "/login", "set-cookie": clearCookie } });
  if (req.method !== "POST") return html(page());
  const auth = await getAuth();
  if (!auth) return html(page("Your PC hasn't connected yet. Is the bot running?"), 503);
  const form = await req.formData().catch(() => null);
  const pw = form ? form.get("password") : "";
  if (!checkPassword(pw, auth)) {
    await new Promise((r) => setTimeout(r, 1200));   // slow down guessing
    return html(page("Wrong password."), 401);
  }
  return new Response(null, { status: 303, headers: { location: "/", "set-cookie": await sessionCookie(auth), "cache-control": "no-store" } });
};

export const config = { path: ["/login", "/logout"], method: ["GET", "POST"] };
