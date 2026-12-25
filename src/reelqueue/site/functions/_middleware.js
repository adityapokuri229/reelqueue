// Password login for the dashboard. The reel files stay open, because Instagram has to fetch them,
// and so does due.json, which holds only post times. A signed cookie keeps you in for 30 days.
const COOKIE = "rq_session";
const OPEN = /^\/([0-9a-f]{24}\/(reel\.mp4|cover\.png)|due\.json)$/;
const MAX_TRIES = 10; // per IP address, per 15 minutes
const HEADERS = {
  "x-frame-options": "DENY",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
  "x-robots-tag": "noindex",
};

async function sign(secret) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, enc.encode("reelqueue-session-v1"));
  return [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// compare without leaking how many characters matched
function same(a, b) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

function login(status, message = "") {
  return new Response(`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in</title>
<style>:root{color-scheme:light dark}*{box-sizing:border-box;margin:0}body{min-height:100vh;display:grid;place-items:center;padding:20px;font:16px system-ui,sans-serif;background:light-dark(#f6f6f7,#111214);color:light-dark(#17181a,#f1f1f2)}
form{width:100%;max-width:340px;display:grid;gap:14px}h1{font-size:22px}input,button{font:inherit;padding:12px 14px;border-radius:10px;border:1px solid light-dark(#cfd0d4,#3a3c42);background:light-dark(#fff,#1b1c1f);color:inherit}
button{background:#2563eb;border-color:#2563eb;color:#fff;font-weight:600;cursor:pointer}p{color:light-dark(#b42318,#ff8a80);font-size:14px}</style></head><body>
<form method="post" action="/login"><h1>Reels dashboard</h1><input type="password" name="password" aria-label="Password" placeholder="Password" autofocus autocomplete="current-password" required>${message && `<p role="alert">${message}</p>`}<button>Sign in</button></form></body></html>`,
    { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
}

const redirect = (cookie) => new Response(null, { status: 303, headers: {
  location: "/", "set-cookie": `${COOKIE}=${cookie}; Path=/; HttpOnly; Secure; SameSite=Lax` } });

async function gate({ request, env, next }) {
  const path = new URL(request.url).pathname;
  if (OPEN.test(path)) return next();
  // fail closed: no password or no attempt counter means no dashboard
  if (!env.DASH_PASSWORD || !env.LIMITER) return new Response("Dashboard not set up. Run `reelqueue dashboard-setup`.", { status: 503 });
  const token = await sign(env.DASH_PASSWORD);

  if (path === "/login" && request.method === "POST") {
    const counter = env.LIMITER.get(env.LIMITER.idFromName(request.headers.get("cf-connecting-ip") || "unknown"));
    const hit = async (op) => (await (await counter.fetch(`https://limiter/${op}`)).json()).n;
    const locked = "Too many wrong tries. Wait 15 minutes.";
    if ((await hit("check")) >= MAX_TRIES) return login(429, locked);
    const given = (await request.formData()).get("password");
    if (!same(await sign(typeof given === "string" && given ? given : " "), token)) {
      return (await hit("fail")) >= MAX_TRIES ? login(429, locked) : login(401, "Wrong password. Try again.");
    }
    await hit("reset");
    return redirect(`${token}; Max-Age=2592000`);
  }
  if (path === "/logout") return redirect("; Max-Age=0");
  const cookie = (request.headers.get("cookie") || "").split(/;\s*/).find((c) => c.startsWith(COOKIE + "="));
  if (cookie && same(cookie.slice(COOKIE.length + 1), token)) return next();
  if (path.startsWith("/api/") || path.endsWith(".json")) return Response.json({ error: "signed out" }, { status: 401 });
  return login(200);
}

export async function onRequest(ctx) {
  const res = await gate(ctx);
  const out = new Response(res.body, res);
  for (const [k, v] of Object.entries(HEADERS)) out.headers.set(k, v);
  return out;
}
