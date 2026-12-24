"""Instagram Graph API: list reels, publish a reel from public URLs."""
import time

from ..config import secret
from ..errors import ReelqueueError
from ..rules import Item
from ..store import parse_time
from .http import request


class Instagram:
    def __init__(self, cfg):
        self.api = "https://graph.facebook.com/" + cfg.instagram.get("api_version", "v27.0")

    def _call(self, method, path, **params):
        token = secret("IG_ACCESS_TOKEN")
        kw = {"params": params} if method == "GET" else {"form": params}
        return request(method, f"{self.api}/{path}", token, **kw)[0]

    def live(self) -> list[Item]:
        """The latest reels. Item.title is the full caption."""
        media = self._call("GET", f"{secret('IG_USER_ID')}/media", limit="100",
                           fields="id,caption,permalink,timestamp,media_product_type")["data"]
        self.links = {m["id"]: m.get("permalink", "") for m in media}
        return [Item("instagram", parse_time(m["timestamp"]), "live", m.get("caption", ""), m["id"])
                for m in media if m.get("media_product_type") == "REELS"]

    def link(self, media_id):
        return self.links.get(media_id, "")

    def publish(self, reel):
        """Returns (media id, permalink, timestamp)."""
        user = secret("IG_USER_ID")
        c = self._call("POST", f"{user}/media", media_type="REELS", video_url=reel.meta["video_url"],
                       cover_url=reel.meta["cover_url"], share_to_feed="true", caption=reel.caption)["id"]
        for _ in range(60):
            s = self._call("GET", c, fields="status_code,status")
            if s["status_code"] == "FINISHED":
                break
            if s["status_code"] in ("ERROR", "EXPIRED"):
                raise ReelqueueError(f"Instagram could not process {reel.name}: {s.get('status')}")
            time.sleep(10)
        else:
            raise ReelqueueError(f"Instagram took over 10 minutes to process {reel.name}")
        media = self._call("POST", f"{user}/media_publish", creation_id=c)["id"]
        try:
            info = self._call("GET", media, fields="permalink,timestamp")
        except ReelqueueError:  # it is live; losing the link must not lose that fact
            info = {}
        return media, info.get("permalink", ""), info.get("timestamp")
