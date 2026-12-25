"""YouTube Data API: list the channel, upload with publishAt, move, delete."""
import subprocess
import tempfile
from datetime import timezone
from pathlib import Path

from ..config import secret
from ..errors import QuotaReached, ReelqueueError
from ..rules import Item
from ..store import parse_time
from .http import ApiError, request

API = "https://www.googleapis.com/youtube/v3/"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/"
THUMB_MAX = 2 * 1024 * 1024
# videos.update replaces the whole status part: anything not sent back is reset to its default
KEEP = ("license", "embeddable", "publicStatsViewable", "selfDeclaredMadeForKids", "containsSyntheticMedia")


def utc(at):
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class YouTube:
    def __init__(self, cfg):
        self.cfg, self._token = cfg.youtube, None

    @property
    def token(self):
        if not self._token:
            self._token = request("POST", "https://oauth2.googleapis.com/token", form={
                "client_id": secret("YT_CLIENT_ID"), "client_secret": secret("YT_CLIENT_SECRET"),
                "refresh_token": secret("YT_REFRESH_TOKEN"), "grant_type": "refresh_token"})[0]["access_token"]
        return self._token

    def _call(self, method, path, **kw):
        try:
            return request(method, API + path, self.token, **kw)[0]
        except ApiError as e:
            if "quotaExceeded" in e.body or "uploadLimitExceeded" in e.body:
                raise QuotaReached("YouTube's daily API or upload limit is used up; try again tomorrow") from None
            raise

    def items(self, known_ids=()) -> list[Item]:
        """Everything on the channel. `known_ids` are looked up directly too, because the
        uploads playlist can lag behind a fresh upload."""
        ch = self._call("GET", "channels", params={"part": "contentDetails", "mine": "true"}).get("items")
        if not ch:
            raise ReelqueueError("this Google sign-in has no YouTube channel; run `reelqueue auth` and pick the right one")
        playlist, ids, page = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"], [], ""
        while True:
            try:
                r = self._call("GET", "playlistItems", params={
                    "part": "contentDetails", "maxResults": 50, "playlistId": playlist, "pageToken": page})
            except ApiError as e:
                if e.status == 404:  # a channel with no uploads has no playlist
                    break
                raise
            ids += [i["contentDetails"]["videoId"] for i in r["items"]]
            page = r.get("nextPageToken")
            if not page:
                break
        ids, out = list(dict.fromkeys([*ids, *known_ids])), []
        for n in range(0, len(ids), 50):
            for v in self._call("GET", "videos", params={"part": "snippet,status", "id": ",".join(ids[n:n + 50])})["items"]:
                s = v["status"]
                if s.get("publishAt"):
                    state, at = "scheduled", parse_time(s["publishAt"])
                elif s["privacyStatus"] == "public":
                    state, at = "live", parse_time(v["snippet"]["publishedAt"])
                else:
                    state, at = "private", None
                out.append(Item("youtube", at, state, v["snippet"]["title"], v["id"]))
        return out

    def upload(self, reel, title, description, tags, at):
        """Private upload that YouTube publishes itself at `at`. Returns the video id."""
        meta = {"snippet": {"title": title, "description": description, "tags": tags,
                            "categoryId": str(self.cfg.get("category_id", "22"))},
                "status": {"privacyStatus": "private", "publishAt": utc(at),
                           "selfDeclaredMadeForKids": bool(self.cfg.get("made_for_kids", False))}}
        size = reel.video.stat().st_size
        try:
            _, headers = request("POST", UPLOAD + "videos", self.token, body=meta,
                                 params={"uploadType": "resumable", "part": "snippet,status"},
                                 headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
        except ApiError as e:
            if "quotaExceeded" in e.body or "uploadLimitExceeded" in e.body:
                raise QuotaReached("YouTube's daily upload limit is used up; the rest go up on the next run") from None
            raise
        with reel.video.open("rb") as f:
            return request("PUT", headers["Location"], self.token, data=f, timeout=600,
                           headers={"Content-Type": "video/mp4", "Content-Length": str(size)})[0]["id"]

    def set_thumbnail(self, video_id, cover: Path):
        """Returns None if set, or the reason it was not. Never fatal."""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                kind = "image/png"
                if cover.stat().st_size > THUMB_MAX:
                    small = Path(tmp) / "cover.jpg"
                    subprocess.run(["ffmpeg", "-v", "error", "-i", str(cover), "-q:v", "4", str(small)], check=True)
                    cover, kind = small, "image/jpeg"
                request("POST", UPLOAD + "thumbnails/set", self.token, params={"videoId": video_id},
                        data=cover.read_bytes(), headers={"Content-Type": kind})
        except ApiError as e:
            if e.status == 403:
                return "this channel may not set custom thumbnails (verify its phone number at youtube.com/verify)"
            return str(e)
        except (OSError, subprocess.CalledProcessError, ReelqueueError) as e:
            return str(e)

    def move(self, video_id, at):
        found = self._call("GET", "videos", params={"part": "status", "id": video_id})["items"]
        if not found:
            raise ReelqueueError(f"video {video_id} is no longer on the channel")
        old = found[0]["status"]
        if old["privacyStatus"] != "private":
            raise ReelqueueError(f"video {video_id} is already {old['privacyStatus']}; it cannot be rescheduled")
        status = {k: old[k] for k in KEEP if k in old} | {"privacyStatus": "private", "publishAt": utc(at)}
        self._call("PUT", "videos", params={"part": "status"}, body={"id": video_id, "status": status})

    def delete(self, video_id):
        try:
            self._call("DELETE", "videos", params={"id": video_id})
        except ApiError as e:
            if e.status != 404:
                raise


def authorise(root: Path):
    """One-time browser sign-in. Saves YT_REFRESH_TOKEN to .env."""
    import http.server
    import secrets
    import urllib.parse
    import webbrowser
    state, got = secrets.token_urlsafe(16), {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if q.get("state") == state:
                got.update(q)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab.")

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    client = {"client_id": secret("YT_CLIENT_ID"), "redirect_uri": redirect}
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(client | {
        "response_type": "code", "access_type": "offline", "prompt": "consent select_account", "state": state,
        "scope": "https://www.googleapis.com/auth/youtube https://www.googleapis.com/auth/youtube.upload "
                 "https://www.googleapis.com/auth/yt-analytics.readonly"})
    print("Open this link if a browser did not open:\n" + url, flush=True)
    webbrowser.open(url)
    while not got:
        server.handle_request()
    if "code" not in got:
        raise ReelqueueError(f"sign-in was refused: {got.get('error')}")
    tok = request("POST", "https://oauth2.googleapis.com/token", form=client | {
        "code": got["code"], "client_secret": secret("YT_CLIENT_SECRET"), "grant_type": "authorization_code"})[0]
    env = root / ".env"
    lines = [x for x in (env.read_text().splitlines() if env.exists() else []) if not x.startswith("YT_REFRESH_TOKEN=")]
    env.touch(mode=0o600)
    env.write_text("\n".join([*lines, "YT_REFRESH_TOKEN=" + tok["refresh_token"]]) + "\n")
    ch = request("GET", API + "channels", tok["access_token"], params={"part": "snippet", "mine": "true"})[0].get("items", [])
    print("Saved to .env. Channel:", ", ".join(c["snippet"]["title"] for c in ch) or "none found")
