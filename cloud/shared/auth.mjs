// Shared checks for the online dashboard: the PC's push token, the login password, the session cookie.
import { createHash, createHmac, pbkdf2Sync, randomBytes, timingSafeEqual } from "node:crypto";
import { getStore } from "@netlify/blobs";
import { PUSH_HASH } from "./push_hash.mjs";

export const store = (name) => getStore({ name, consistency: "strong" });

const same = (a, b) => {
  const x = Buffer.from(String(a)), y = Buffer.from(String(b));
  return x.length === y.length && timingSafeEqual(x, y);
};

// The PC proves itself with CLOUD_PUSH_TOKEN; this site only knows its SHA-256.
export function checkPush(token) {
  if (!token || !PUSH_HASH) return false;
  return same(createHash("sha256").update(token).digest("hex"), PUSH_HASH);
}

// The PC sends {salt, iter, hash}: PBKDF2-SHA256 of CLOUD_VIEW_PASSWORD. The password never comes here.
export async function getAuth() {
  const e = await store("snap").get("auth", { type: "json" });
  return e && e.data && e.data.hash ? e.data : null;
}

export function checkPassword(password, auth) {
  if (!password || !auth) return false;
  const h = pbkdf2Sync(String(password), Buffer.from(auth.salt, "hex"), auth.iter, 32, "sha256").toString("hex");
  return same(h, auth.hash);
}

async function cookieKey() {
  const s = store("meta");
  let k = await s.get("cookiekey");
  if (!k) {
    await s.set("cookiekey", randomBytes(32).toString("hex"), { onlyIfNew: true });
    k = await s.get("cookiekey");
  }
  return k;
}

const DAYS = 30;
const mac = async (exp, auth) => createHmac("sha256", await cookieKey()).update(`${exp}.${auth.hash}`).digest("hex");

// A login lasts 30 days. Changing the password on the PC ends every login (the hash is in the MAC).
export async function sessionCookie(auth) {
  const exp = Date.now() + DAYS * 86400e3;
  return `tb_session=${exp}.${await mac(exp, auth)}; Path=/; Max-Age=${DAYS * 86400}; HttpOnly; Secure; SameSite=Lax`;
}

export const clearCookie = "tb_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax";

export async function loggedIn(req) {
  const m = (req.headers.get("cookie") || "").match(/(?:^|;\s*)tb_session=(\d+)\.([0-9a-f]{64})/);
  if (!m || Number(m[1]) < Date.now()) return false;
  const auth = await getAuth();
  if (!auth) return false;
  return same(await mac(m[1], auth), m[2]);
}
