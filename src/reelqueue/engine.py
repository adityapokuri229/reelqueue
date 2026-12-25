"""Every operation. Reads the platforms before changing anything, and saves after each step."""
import secrets
from dataclasses import replace
from datetime import datetime, timedelta

from . import media, rules
from .errors import Clash, QuotaReached, ReelqueueError
from .rules import Item, norm

LEAD = timedelta(minutes=20)  # the runner wakes every 15 minutes
BOTH = ("instagram", "youtube")


def first_line(caption):
    return (caption.strip().splitlines() or [""])[0]


class Engine:
    def __init__(self, cfg, store, host, ig, yt, now=None, log=print, confirm=lambda q: False):
        self.cfg, self.store, self.host, self.ig, self.yt = cfg, store, host, ig, yt
        self.now = now or (lambda: datetime.now(cfg.timezone))
        self.log, self.confirm, self.tz = log, confirm, cfg.timezone

    # ---------- reading ----------

    def fmt(self, at):
        return at.astimezone(self.tz).strftime("%a %d %b %Y %H:%M") if at else "no time set"

    def board(self) -> list[Item]:
        """Everything live and upcoming, read from the platforms, tagged with the reel it belongs to."""
        return self._instagram() + (self._youtube() if self.cfg.youtube_enabled else [])

    def _instagram(self):
        reels = list(self.store.reels.values())
        by_id = {r.meta["media_id"]: r for r in reels if r.meta.get("media_id")}
        waiting = {norm(r.caption): r for r in reels if r.status in ("scheduled", "held") and r.caption}
        out, seen = [], set()
        for i in self.ig.live():
            r = by_id.get(i.id) or waiting.get(norm(i.title))
            at = i.at
            if r and r.name not in seen:
                seen.add(r.name)
                at = r.ig_time or i.at  # a post that slipped past midnight still counts for its own day
            else:
                r = None
            out.append(Item("instagram", at, "live", first_line(i.title), i.id, r.name if r else "",
                            bool(r and r.allows_same_day("instagram"))))
        for r in reels:
            if r.name not in seen and r.status in ("scheduled", "published"):
                out.append(Item("instagram", r.ig_time, "live" if r.status == "published" else "scheduled",
                                first_line(r.caption), r.meta.get("media_id", ""), r.name, r.allows_same_day("instagram")))
        return out

    def _youtube(self):
        owner = {r.yt["id"]: r for r in self.store.reels.values() if r.yt.get("id")}
        return [replace(i, reel=owner[i.id].name, same_day_ok=owner[i.id].allows_same_day("youtube"))
                if i.id in owner else i for i in self.yt.items(tuple(owner))]

    def sync(self, platforms=BOTH) -> list[Item]:
        """Bring post.json in line with the platforms, then return the board."""
        items = self.board() if "youtube" in platforms else self._instagram()
        for i in items:
            r = self.store.reels.get(i.reel)
            if not r:
                continue
            if i.platform == "instagram" and i.state == "live" and r.status in ("scheduled", "held"):
                r.meta.pop("held", None)
                r.meta.update(status="published", media_id=i.id, permalink=self.ig.link(i.id),
                              published_at=r.meta.get("post_at") or i.at.isoformat())
                self.store.save(r)
                self.log(f"{r.name}: already live on Instagram, recorded")
            elif i.platform == "youtube" and self._record(r, i):
                self.store.save(r)
        return items

    def _record(self, reel, item) -> bool:
        """Copy the channel's view of a video into post.json. True if anything changed."""
        new = {k: v for k, v in reel.yt.items() if k not in ("publish_at", "published_at")}
        new.update(id=item.id, url=f"https://youtube.com/shorts/{item.id}", title=item.title, state=item.state)
        if item.at:
            new["publish_at" if item.state == "scheduled" else "published_at"] = item.at.astimezone(self.tz).isoformat()
        changed = new != reel.yt
        reel.meta["youtube"] = new
        return changed

    def verify(self) -> tuple[list[Item], list[str]]:
        """Read-only. Returns the board (sorted) and a list of problems."""
        items, bad = self.board(), []
        skip = set(self.cfg.ignore)
        shown = [i for i in items if not (i.id and i.id in skip)]
        name = lambda i: f"{i.reel or i.title or 'untitled'}{f' ({i.id})' if i.id else ''}"
        for platform, day, group in rules.same_day(shown, self.tz):
            bad.append(f"same day: {platform} has {len(group)} posts on {day:%a %d %b %Y}: " + ", ".join(map(name, group)))
        for platform, title, group in rules.duplicates(shown):
            bad.append(f"duplicate title: {platform} has {title!r} {len(group)} times: " + ", ".join(map(name, group)))
        on_youtube = {i.id: i for i in items if i.platform == "youtube"}
        for r in self.store.reels.values():
            if r.status == "held":
                bad.append(f"held: {r.name} was not posted: {r.meta.get('held')}")
            if r.status == "scheduled" and self._late(r) and not any(
                    i.reel == r.name and i.platform == "instagram" and i.state == "live" for i in items):
                bad.append(f"missed: {r.name} was due {self.fmt(r.ig_time)} and is not live")
            if not self.cfg.youtube_enabled or r.yt.get("id") in skip:
                continue
            if r.yt.get("deleted_id") in on_youtube:
                bad.append(f"not deleted: {r.name} was cancelled but {r.yt['deleted_id']} is still on YouTube")
            if r.yt.get("id"):
                found = on_youtube.get(r.yt["id"])
                if not found:
                    bad.append(f"missing: {r.name}'s video {r.yt['id']} is not on the channel "
                               f"(deleted by hand? run `cancel` to record it, or `requeue` to upload it again)")
                elif found.state == "private":
                    bad.append(f"stuck: {r.name}'s video {found.id} is private with no publish time")
                elif found.state == "scheduled" and found.at != r.yt_time:
                    bad.append(f"moved: {r.name} is at {self.fmt(found.at)} on YouTube but {self.fmt(r.yt_time)} "
                               "in post.json (run `sync`)")
        far = datetime(9000, 1, 1, tzinfo=self.tz)
        return sorted(shown, key=lambda i: (i.at or far, i.platform)), bad

    def _late(self, reel):
        return self.now() - reel.ig_time > timedelta(hours=self.cfg.max_late_hours)

    # ---------- guards ----------

    def _guard_day(self, items, reel, platform, at, allow):
        """One post per platform per day."""
        day = at.astimezone(self.tz).date()
        others = rules.on_day(items, platform, day, self.tz, ignore_reel=reel.name)
        if others and not allow:
            raise Clash(f"{platform} already has a post on {day:%a %d %b}: "
                        + ", ".join(f"{i.reel or i.title} at {self.fmt(i.at)} ({i.state})" for i in others)
                        + ". Pick another day, `shift` that one, or pass --allow-same-day")
        flags = set(reel.meta.get("allow_same_day", [])) - {platform}
        if others:
            flags.add(platform)
        reel.meta["allow_same_day"] = sorted(flags)
        if not flags:
            del reel.meta["allow_same_day"]

    def _guard_time(self, at):
        if at < self.now() + LEAD:
            raise ReelqueueError(f"{self.fmt(at)} is less than 20 minutes away")

    def _copies(self, items, reel):
        """Videos on the channel with this reel's title that no other reel owns."""
        title = norm(media.youtube_text(reel, self.cfg)[0])
        return [i for i in items if i.platform == "youtube" and norm(i.title) == title and i.reel in ("", reel.name)]

    # ---------- changing ----------

    def schedule(self, name, at, platform="instagram", allow=False):
        reel = self.store.get(name)
        self._guard_time(at)
        bad = media.problems(reel, self.cfg.check_media)
        if bad:
            raise ReelqueueError(f"{name} is not ready:\n  - " + "\n  - ".join(bad))
        items = self.sync()
        before = dict(reel.meta)
        try:
            (self._schedule_instagram if platform == "instagram" else self._schedule_youtube)(reel, items, at, allow)
        except Exception:
            if platform == "instagram" or not reel.yt.get("id"):
                reel.meta = before
            raise
        self.log(f"{name}: {platform} {self.fmt(at)}")

    def _schedule_instagram(self, reel, items, at, allow):
        if reel.status == "published":
            raise ReelqueueError(f"{reel.name} is already on Instagram: {reel.meta.get('permalink')}")
        if any(norm(i.title) == norm(reel.caption) for i in self.ig.live()):
            raise ReelqueueError(f"a reel with {reel.name}'s exact caption is already live on Instagram")
        for r in self.store.reels.values():
            if r.name != reel.name and r.status == "scheduled" and norm(r.caption) == norm(reel.caption):
                raise ReelqueueError(f"{r.name} is already scheduled with the same caption")
        self._guard_day(items, reel, "instagram", at, allow)
        slug = reel.meta.get("slug") or f"{secrets.token_hex(12)}"
        video, cover = self.host.urls(slug)
        reel.meta.pop("held", None)
        reel.meta.update(status="scheduled", post_at=at.isoformat(), slug=slug, video_url=video, cover_url=cover)
        self._deploy()
        self.host.check(slug)
        self.store.save(reel)
        if reel.yt.get("deleted"):
            self.log(f"note: {reel.name}'s YouTube copy was removed on purpose, so the queue will skip it "
                     f"(`requeue` to change that)")

    def _schedule_youtube(self, reel, items, at, allow):
        self._need_youtube()
        current = next((i for i in items if i.id and i.id == reel.yt.get("id")), None)
        if current and current.state != "scheduled":
            raise ReelqueueError(f"{reel.name} is already on YouTube ({current.state}): {reel.yt['url']}")
        copies = [i for i in self._copies(items, reel) if i is not current]
        if copies:
            raise ReelqueueError(f"YouTube already has a video titled like {reel.name}: "
                                 + ", ".join(f"{i.id} ({i.state})" for i in copies) + ". Delete it first")
        self._guard_day(items, reel, "youtube", at, allow)
        if current:
            self.yt.move(current.id, at)
            self._record(reel, replace(current, at=at))
            self.store.save(reel)
        else:
            reel.meta.pop("youtube", None)
            self._upload(reel, at)

    def _need_youtube(self):
        if not self.cfg.youtube_enabled:
            raise ReelqueueError("YouTube is turned off in reelqueue.toml")

    def _deploy(self):
        self.host.deploy(list(self.store.reels.values()))

    def _upload(self, reel, at):
        title, desc, tags = media.youtube_text(reel, self.cfg)
        vid = self.yt.upload(reel, title, desc, tags, at)
        self._record(reel, Item("youtube", at, "scheduled", title, vid))
        self.store.save(reel)  # before anything else can fail: an unrecorded upload gets uploaded twice
        why = self.yt.set_thumbnail(vid, reel.cover) if reel.cover.exists() else "no cover.png"
        if why:
            self.log(f"{reel.name}: cover not set as YouTube thumbnail: {why}")

    def cancel(self, name, platforms=BOTH, delete_public=False):
        reel = self.store.get(name)
        items = self.sync()
        did = []
        if "youtube" in platforms and self.cfg.youtube_enabled:
            video = next((i for i in items if i.id and i.id == reel.yt.get("id")), None)
            if video and video.state == "live" and not delete_public:
                raise ReelqueueError(f"{name} is public on YouTube ({reel.yt['url']}). Deleting loses its views and "
                                     "comments for good; pass --delete-public if you mean it")
            if video and not self.confirm(f"Permanently delete {name} from YouTube ({video.state}, {self.fmt(video.at)})?"):
                raise ReelqueueError("nothing was changed")
            if video:
                self.yt.delete(video.id)
                did.append(f"deleted {video.id} from YouTube")
            if video or reel.yt.get("id") or (platforms == ("youtube",) and not reel.yt.get("deleted")):
                reel.meta["youtube"] = {"deleted": True, "deleted_id": reel.yt.get("id"),
                                        "deleted_at": self.now().isoformat(timespec="seconds")}
                self.store.save(reel)
                did.append("the YouTube queue will never upload it again")
        if "instagram" in platforms:
            if reel.status in ("scheduled", "held"):
                for k in ("post_at", "slug", "video_url", "cover_url", "held"):
                    reel.meta.pop(k, None)
                reel.meta["status"] = "draft"
                self.store.save(reel)
                did.append("back to draft on Instagram")
                try:
                    self._deploy()
                except ReelqueueError as e:
                    self.log(f"warning: cancelled, but its files are still hosted: {e}")
            elif reel.status == "published":
                self.log(f"{name} is live on Instagram; delete it in the app if you want it gone: {reel.meta.get('permalink')}")
        self.log(f"{name}: " + ("; ".join(did) or "nothing to cancel"))
        if "youtube" in platforms and self.cfg.youtube_enabled:
            for i in self._copies(self.board(), reel):
                self.log(f"warning: YouTube still has {i.id} with the same title ({i.state}); delete it in YouTube Studio")

    def requeue(self, name):
        """Undo the deleted-on-purpose marker."""
        self._need_youtube()
        reel = self.store.get(name)
        items = self.sync()
        if any(i.id == reel.yt.get("id") for i in items if i.id) or self._copies(items, reel):
            raise ReelqueueError(f"{name} is still on YouTube; `cancel` it first")
        if reel.meta.pop("youtube", None) is None:
            raise ReelqueueError(f"{name} is not marked as removed")
        self.store.save(reel)
        self.log(f"{name}: the queue may upload it to YouTube again")

    def shift(self, name, days=1, platforms=BOTH, allow=False):
        """Move one reel and every later one by `days`, on each platform where it is still upcoming."""
        self.store.get(name)
        if not days:
            raise ReelqueueError("--days cannot be 0")
        items = self.sync()
        plans = {}
        for p in platforms:
            upcoming = {i.reel: i for i in items if i.platform == p and i.state == "scheduled" and i.reel}
            if name not in upcoming:
                continue
            new = rules.shift({n: i.at for n, i in upcoming.items()}, name, days, self.tz)
            for at in new.values():
                self._guard_time(at)
            here = [i for i in items if i.platform == p]
            old_groups = {frozenset(map(id, g)) for _, _, g in rules.same_day(here, self.tz)}
            moved = {id(upcoming[n]): at for n, at in new.items()}
            after = [replace(i, at=moved.get(id(i), i.at)) for i in here]
            origin = {id(a): id(b) for a, b in zip(after, here)}
            clashed = set()
            for _, day, g in rules.same_day(after, self.tz):
                if frozenset(origin[id(i)] for i in g) in old_groups:
                    continue  # it was already clashing; `verify` reports it
                if not allow:
                    raise Clash(f"shifting would put {len(g)} {p} posts on {day:%a %d %b}: "
                                + ", ".join(i.reel or i.title for i in g) + ". Nothing was moved")
                clashed |= {i.reel for i in g if i.reel in new}
            plans[p] = (upcoming, new, clashed)
        if not plans:
            raise ReelqueueError(f"{name} has nothing upcoming to shift on {' or '.join(platforms)}")
        # YouTube first: it is the one that can fail
        for p in sorted(plans, reverse=True):
            upcoming, new, clashed = plans[p]
            if p == "youtube":
                self._move_videos(upcoming, new, days)
            for n, at in sorted(new.items(), key=lambda x: x[1]):
                r = self.store.get(n)
                if p == "youtube":
                    self._record(r, replace(upcoming[n], at=at))
                else:
                    r.meta["post_at"] = at.isoformat()
                if n in clashed:
                    r.meta["allow_same_day"] = sorted({*r.meta.get("allow_same_day", []), p})
                self.store.save(r)
                self.log(f"{n}: {p} {self.fmt(upcoming[n].at)} -> {self.fmt(at)}")
        if "instagram" in plans:
            try:
                self._deploy()  # the timer and dashboard read the times from the site
            except ReelqueueError as e:
                self.log(f"warning: moved, but the site still shows the old times (run `deploy`): {e}")

    def _move_videos(self, upcoming, new, days):
        """Furthest first, so no two Shorts ever share a day midway. Puts everything back on failure."""
        done = []
        try:
            for n in sorted(new, key=new.get, reverse=days > 0):
                self.yt.move(upcoming[n].id, new[n])
                done.append(n)
        except Exception as e:
            stuck = []
            for n in reversed(done):
                try:
                    self.yt.move(upcoming[n].id, upcoming[n].at)
                except Exception:
                    stuck.append(n)
            raise ReelqueueError(f"YouTube refused a move: {e}. " + (
                f"Could not move back: {', '.join(stuck)}; run `verify`" if stuck else "Everything was moved back")) from e

    # ---------- unattended ----------

    def post_due(self) -> bool:
        """Publish at most one due reel. False if a reel had to be held."""
        waiting = lambda: sorted((r for r in self.store.reels.values() if r.status == "scheduled" and r.ig_time <= self.now()),
                                 key=lambda r: r.ig_time)
        if not waiting():
            self.log("nothing due")
            return True
        # Instagram only: a YouTube outage or missing YouTube secrets must not stop a post.
        # Anything already live is recorded here instead of being posted twice.
        self.sync(("instagram",))
        ok = True
        for r in waiting():
            why = self._reason_to_hold(r)
            if why:
                r.meta.update(status="held", held=why)
                self.store.save(r)
                self.log(f"{r.name}: held, not posted: {why}")
                ok = False
                continue
            media_id, link, at = self.ig.publish(r)
            r.meta.update(status="published", media_id=media_id, permalink=link, published_at=at or self.now().isoformat())
            self.store.save(r)
            self.log(f"{r.name}: live on Instagram {link}")
            break
        return ok

    def _reason_to_hold(self, reel):
        if self._late(reel):
            return f"due {self.fmt(reel.ig_time)}, over {self.cfg.max_late_hours:g} hours ago; reschedule it"
        today = self.now().astimezone(self.tz).date()
        live = [i for i in rules.on_day(self._instagram(), "instagram", today, self.tz, ignore_reel=reel.name)
                if i.state == "live"]
        if live and not reel.allows_same_day("instagram") and not any(i.same_day_ok for i in live):
            return f"Instagram already has a reel today: {live[0].reel or live[0].title}; reschedule it"

    def queue(self) -> bool:
        """Give every reel live on Instagram a YouTube slot, in Instagram order, one a day.
        False if an upload failed."""
        self._need_youtube()
        items = [i for i in self.sync() if i.platform == "youtube"]
        taken = {i.at.astimezone(self.tz).date() for i in items if i.at}
        by_id = {i.id: i for i in items}
        one = timedelta(days=1)
        earliest = self.now().astimezone(self.tz).date() + one
        limit, sent, ok = int(self.cfg.youtube.get("max_uploads_per_run", 5)), 0, True
        for r in sorted((r for r in self.store.reels.values() if r.status == "published"), key=lambda r: r.ig_time):
            if r.yt:
                video = by_id.get(r.yt.get("id"))
                if video and video.at:
                    earliest = max(earliest, video.at.astimezone(self.tz).date() + one)
                continue
            title = norm(media.youtube_text(r, self.cfg)[0])
            same = [i for i in items if norm(i.title) == title]
            if same and same[0].reel:
                self.log(f"{r.name}: skipped, {same[0].reel} is on YouTube with the same title; set youtube_title")
                ok = False
                continue
            if same:  # uploaded by a run that died before saving
                self._record(r, same[0])
                same[0].reel = r.name
                self.store.save(r)
                self.log(f"{r.name}: already on YouTube ({same[0].id}), recorded")
                if same[0].at:
                    earliest = max(earliest, same[0].at.astimezone(self.tz).date() + one)
                continue
            if not r.video.exists():
                self.log(f"{r.name}: skipped, final.mp4 is not here")
                ok = False
                continue
            if sent >= limit:
                self.log(f"stopped at {limit} uploads; the rest go up on the next run")
                break
            first = max(earliest, r.ig_time.astimezone(self.tz).date() + timedelta(days=self.cfg.youtube_delay))
            at = rules.next_slot(first, taken, self.cfg.youtube_slot, self.tz)
            try:
                self._upload(r, at)
            except QuotaReached as e:
                self.log(str(e))
                break
            except Exception as e:  # one bad file must not stop the others
                self.log(f"{r.name}: upload failed: {e}")
                ok = False
                continue
            sent += 1
            items.append(Item("youtube", at, "scheduled", r.yt["title"], r.yt["id"], r.name))
            taken.add(at.date())
            earliest = at.date() + one
            self.log(f"{r.name}: YouTube {self.fmt(at)} {r.yt['url']}")
        if not sent and ok:
            self.log("YouTube queue: nothing new to upload")
        return ok
