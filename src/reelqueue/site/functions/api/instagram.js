// Live Instagram numbers. Runs on Cloudflare, so the token never reaches the browser.
const API = "https://graph.facebook.com";
const METRICS = "views,reach,likes,comments,shares,saved,ig_reels_avg_watch_time";
const LIMIT = 40; // one insights call each; Cloudflare's free plan allows 50 calls per request

export async function onRequestGet({ env }) {
  const get = async (path, params) => {
    const r = await fetch(`${API}/${env.IG_API_VERSION || "v27.0"}/${path}?${new URLSearchParams(params)}`,
      { headers: { authorization: `Bearer ${env.IG_ACCESS_TOKEN}` } });
    const j = await r.json();
    if (j.error) throw new Error(j.error.message);
    return j;
  };
  try {
    const user = env.IG_USER_ID;
    const [account, media] = await Promise.all([
      get(user, { fields: "username,followers_count" }),
      get(`${user}/media`, { fields: "id,caption,permalink,timestamp,media_product_type,thumbnail_url", limit: String(LIMIT) }),
    ]);
    const posts = await Promise.all(media.data.filter((m) => m.media_product_type === "REELS").map(async (m) => {
      try {
        const d = await get(`${m.id}/insights`, { metric: METRICS });
        return { ...m, insights: Object.fromEntries(d.data.map((x) => [x.name, x.values[0].value])) };
      } catch (e) { return { ...m, insights: null }; }
    }));
    return Response.json({ at: new Date().toISOString(), account, posts, limit: LIMIT }, { headers: { "cache-control": "no-store" } });
  } catch (e) {
    return Response.json({ error: e.message }, { status: 502 });
  }
}
