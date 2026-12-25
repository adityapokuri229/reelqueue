// Two small jobs next to the site:
// 1. Every 5 minutes: if a reel is due, start the post-due GitHub workflow. The workflow does the
//    posting, so every guardrail lives in one place. Runs that find nothing to do are harmless.
// 2. Count wrong dashboard passwords per IP address (Durable Object, so the count is exact).
const WINDOW_MS = 15 * 60 * 1000;

export class Limiter {
  constructor(state) { this.state = state; }
  async fetch(request) {
    const now = Date.now(), op = new URL(request.url).pathname;
    let d = await this.state.storage.get("d");
    if (!d || now - d.t > WINDOW_MS) d = { n: 0, t: now };
    if (op === "/fail") { d.n += 1; await this.state.storage.put("d", d); }
    if (op === "/reset") { d = { n: 0, t: now }; await this.state.storage.delete("d"); }
    return Response.json(d);
  }
}

// due.json is only refreshed on a deploy, so a posted reel stays listed. Fire when it falls due and
// retry after 15 and 60 minutes, instead of every 5 minutes forever.
export const shouldFire = (due, now) => {
  const late = (now - Date.parse(due)) / 60000;
  return [0, 15, 60].some((m) => late >= m && late < m + 5);
};

async function tick(env, now) {
  const res = await fetch(`${env.SITE}/due.json`, { cache: "no-store" });
  if (!res.ok) throw new Error(`due.json returned ${res.status}`);
  if (!(await res.json()).due.some((t) => shouldFire(t, now))) return "nothing due";
  const r = await fetch(`https://api.github.com/repos/${env.REPO}/actions/workflows/post-due.yml/dispatches`, {
    method: "POST",
    headers: { authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`, accept: "application/vnd.github+json", "user-agent": "reelqueue" },
    body: JSON.stringify({ ref: env.BRANCH }),
  });
  if (!r.ok) throw new Error(`GitHub returned ${r.status}: ${(await r.text()).slice(0, 200)}`);
  return "started post-due";
}

export default {
  fetch: () => new Response("not found", { status: 404 }),
  async scheduled(event, env) {
    console.log(await tick(env, event.scheduledTime)); // an error marks the run as failed in Cloudflare
  },
};
