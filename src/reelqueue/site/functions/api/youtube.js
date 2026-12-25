// Live YouTube numbers. The refresh token stays on Cloudflare.
const TOKEN = "https://oauth2.googleapis.com/token";
const DATA = "https://www.googleapis.com/youtube/v3";
const ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports";

export async function onRequestGet({ env }) {
  try {
    const t = await (await fetch(TOKEN, { method: "POST", body: new URLSearchParams({
      client_id: env.YT_CLIENT_ID, client_secret: env.YT_CLIENT_SECRET,
      refresh_token: env.YT_REFRESH_TOKEN, grant_type: "refresh_token" }) })).json();
    if (!t.access_token) throw new Error(t.error_description || t.error || "sign-in failed");
    const get = async (url, params) => {
      const j = await (await fetch(`${url}?${new URLSearchParams(params)}`, { headers: { authorization: `Bearer ${t.access_token}` } })).json();
      if (j.error) throw new Error(j.error.message);
      return j;
    };
    const ch = (await get(`${DATA}/channels`, { part: "snippet,statistics,contentDetails", mine: "true" })).items?.[0];
    if (!ch) throw new Error("this sign-in has no YouTube channel");
    const list = await get(`${DATA}/playlistItems`, { part: "contentDetails", maxResults: "50", playlistId: ch.contentDetails.relatedPlaylists.uploads });
    const ids = list.items.map((i) => i.contentDetails.videoId).join(",");
    const videos = ids ? (await get(`${DATA}/videos`, { part: "snippet,statistics,status", id: ids })).items : [];
    const watch = {};
    let watchError = null;
    try {
      const a = await get(ANALYTICS, { ids: "channel==MINE", startDate: "2020-01-01", endDate: new Date().toISOString().slice(0, 10),
        metrics: "estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained",
        dimensions: "video", sort: "-estimatedMinutesWatched", maxResults: "200" });
      for (const [id, minutes, seconds, percent, subs] of a.rows || []) watch[id] = { minutes, seconds, percent, subs };
    } catch (e) { watchError = e.message; }
    return Response.json({ at: new Date().toISOString(), watchError,
      channel: { title: ch.snippet.title, subscribers: ch.statistics.hiddenSubscriberCount ? null : +ch.statistics.subscriberCount },
      videos: videos.map((v) => ({ id: v.id, title: v.snippet.title, published: v.snippet.publishedAt, thumb: v.snippet.thumbnails?.medium?.url,
        privacy: v.status.privacyStatus, publishAt: v.status.publishAt || null, views: +(v.statistics.viewCount || 0),
        likes: +(v.statistics.likeCount || 0), comments: +(v.statistics.commentCount || 0), watch: watch[v.id] || null })),
    }, { headers: { "cache-control": "no-store" } });
  } catch (e) {
    return Response.json({ error: e.message }, { status: 502 });
  }
}
