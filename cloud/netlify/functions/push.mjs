// The PC sends the dashboard's data here and gets back any button presses waiting for it.
import { checkPush, store } from "../../shared/auth.mjs";

const ITEMS = ["state", "live", "spyday", "page", "auth"];

export default async (req) => {
  if (!checkPush(req.headers.get("x-push-token"))) return Response.json({ error: "unauthorized" }, { status: 401 });
  let body;
  try { body = await req.json(); } catch { return Response.json({ error: "bad json" }, { status: 400 }); }
  const now = Date.now();
  const snap = store("snap");
  for (const k of ITEMS) if (body[k] !== undefined && body[k] !== null) await snap.setJSON(k, { at: now, data: body[k] });
  await snap.setJSON("pushed", { at: now });

  const cmds = store("cmds"), results = store("results");
  for (const [nonce, status] of Object.entries(body.results || {})) {
    if (!/^[0-9a-f-]{36}$/.test(nonce)) continue;
    await results.setJSON(nonce, { status, at: now });
    await cmds.delete(nonce);
  }
  const { blobs } = await cmds.list();
  const commands = [];
  for (const b of blobs) {
    const c = await cmds.get(b.key, { type: "json" });
    if (c && now - (c.queued || 0) > 15 * 60e3) { await cmds.delete(b.key); continue; }   // nobody picked it up
    if (c) commands.push({ nonce: b.key, payload: c.payload, sig: c.sig });
  }
  return Response.json({ commands });
};

export const config = { path: "/api/push", method: "POST" };
