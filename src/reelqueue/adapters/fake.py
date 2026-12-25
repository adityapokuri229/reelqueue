"""In-memory stand-ins used by --dry, `reelqueue demo` and the tests. No network, no credentials."""
from dataclasses import replace

from ..errors import ReelqueueError
from ..rules import Item


class FakeHost:
    dashboard = False

    def __init__(self):
        self.online = {}

    def urls(self, slug):
        return f"https://example.test/{slug}/reel.mp4", f"https://example.test/{slug}/cover.png"

    def deploy(self, reels):
        self.online = {r.meta["slug"]: r.meta["post_at"] for r in reels if r.status == "scheduled"}

    def check(self, slug):
        if slug not in self.online:
            raise ReelqueueError(f"{slug} did not come online")


class FakeInstagram:
    def __init__(self, now):
        self.now, self.posts, self.n = now, [], 0

    def live(self):
        return [replace(i) for i in self.posts]

    def link(self, media_id):
        return f"https://instagram.example.test/{media_id}"

    def publish(self, reel):
        self.n += 1
        mid = f"ig-{self.n}"
        self.posts.append(Item("instagram", self.now(), "live", reel.caption, mid))
        return mid, self.link(mid), self.now().isoformat()


class FakeYouTube:
    def __init__(self, now):
        self.now, self.videos, self.n = now, {}, 0

    def items(self, known_ids=()):
        for v in self.videos.values():
            if v.state == "scheduled" and v.at <= self.now():
                v.state = "live"
        return [replace(v) for v in self.videos.values()]

    def upload(self, reel, title, description, tags, at):
        self.n += 1
        vid = f"yt-{self.n}"
        self.videos[vid] = Item("youtube", at, "scheduled", title, vid)
        return vid

    def set_thumbnail(self, video_id, cover):
        return None

    def move(self, video_id, at):
        if self.videos[video_id].state != "scheduled":
            raise ReelqueueError(f"{video_id} is already public")
        self.videos[video_id].at = at

    def delete(self, video_id):
        self.videos.pop(video_id, None)


def seeded(store, now):
    """Fakes that start out matching what post.json says, for --dry."""
    host, ig, yt = FakeHost(), FakeInstagram(now), FakeYouTube(now)
    for r in store.reels.values():
        if r.status == "published":
            ig.posts.append(Item("instagram", r.ig_time, "live", r.caption, r.meta.get("media_id") or r.name))
        if r.yt_time:
            state = "scheduled" if r.yt_time > now() else "live"
            yt.videos[r.yt["id"]] = Item("youtube", r.yt_time, state, r.yt.get("title", r.name), r.yt["id"])
    return host, ig, yt
