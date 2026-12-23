// The dashboard itself, behind the login: the page and its data are the latest copies the PC pushed.
// Button presses are queued here (signed in the browser with the webhook secret) for the PC to run.
import { loggedIn, store } from "../../shared/auth.mjs";

const json = (body, status = 200, headers = {}) =>
  Response.json(body, { status, headers: { "cache-control": "no-store", ...headers } });

// Runs in the page: marks it as the online copy and shows a bar when the PC stops sending updates.
const INJECT = `<script>window.TB_CLOUD=1;(()=>{const f=window.fetch.bind(window);let bar;
window.fetch=async(u,o)=>{const r=await f(u,o);if(String(u).startsWith('/api/state')){const at=+r.headers.get('x-pushed-at')||0,
age=at?Math.round((Date.now()-at)/60000):null;bar||=Object.assign(document.createElement('div'),{style:'position:fixed;left:0;right:0;bottom:0;z-index:99;padding:8px 12px;font:14px system-ui;text-align:center;background:#7f1d1d;color:#fff;display:none'});
if(!bar.isConnected)document.body.append(bar);if(r.status===401){location.href='/login';}
const stale=age===null||age>=3;bar.style.display=stale?'block':'none';
bar.textContent=age===null?'Your PC has not sent any data yet.':'Your PC has not sent an update for '+age+' min. Is it on and is the bot running?';}return r;};})();</script>`;

async function item(name) {
  const e = await store("snap").get(name, { type: "json" });
  return e || null;
}

export default async (req) => {
  const url = new URL(req.url), path = url.pathname;
  if (!(await loggedIn(req))) {
    if (path === "/" || path === "/dashboard") return new Response(null, { status: 302, headers: { location: "/login" } });
    return json({ error: "unauthorized" }, 401);
  }

  if (path === "/" || path === "/dashboard") {
    const e = await item("page");
    if (!e) return new Response("Your PC hasn't sent the dashboard yet. Is the bot running?", { status: 503 });
    const html = String(e.data).replace("</head>", `${INJECT}</head>`);
    return new Response(html, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
  }

  if (path === "/api/state" || path === "/api/live" || path === "/api/spyday") {
    const e = await item(path.slice(5));
    if (!e) return json({ error: "no data from the PC yet" }, 503);
    return json(e.data, 200, { "x-pushed-at": String(e.at) });
  }

  if (path === "/health") {
    const p = await item("pushed");
    return json({ ok: true, pushed_at: p ? p.at : null });
  }

  if (path === "/api/result") {
    const nonce = url.searchParams.get("nonce") || "";
    if (!/^[0-9a-f-]{36}$/.test(nonce)) return json({ error: "bad nonce" }, 400);
    const r = await store("results").get(nonce, { type: "json" });
    return json({ status: r ? r.status : null });
  }

  if (path === "/api/command" && req.method === "POST") {
    const text = await req.text();
    if (text.length > 10_000) return json({ error: "too big" }, 413);
    let body, inner;
    try { body = JSON.parse(text); inner = JSON.parse(body.payload); } catch { return json({ error: "bad json" }, 400); }
    if (typeof body.payload !== "string" || !/^[0-9a-f]{64}$/.test(String(body.sig))) return json({ error: "unsigned" }, 400);
    const nonce = String(inner.nonce || "");
    if (!/^[0-9a-f-]{36}$/.test(nonce)) return json({ error: "bad nonce" }, 400);
    const { modified } = await store("cmds").setJSON(nonce, { payload: body.payload, sig: body.sig, queued: Date.now() }, { onlyIfNew: true });
    if (!modified) return json({ error: "already sent" }, 409);
    return json({ status: "queued for your PC" }, 202);
  }

  return json({ error: "not found" }, 404);
};

export const config = {
  path: ["/", "/dashboard", "/api/state", "/api/live", "/api/spyday", "/api/command", "/api/result", "/health"],
};
