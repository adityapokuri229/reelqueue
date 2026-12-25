"""Every operation. Reads the platforms before changing anything, and saves after each step."""
import copy
import secrets
from dataclasses import replace
from datetime import datetime, timedelta

from . import media, rules
from .errors import Clash, ReelqueueError
from .rules import Item, norm

LEAD = timedelta(minutes=20)  # the runner wakes every 15 minutes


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
        return self._read(self.cfg.platforms)

    def _read(self, platforms):
        return [i for p in platforms for i in (self._instagram() if p == "instagram" else self._youtube())]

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

    def sync(self, platforms=None) -> list[Item]:
        """Bring post.json in line with the platforms, then return the board."""
        items = self._read(platforms or self.cfg.platforms)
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
            if "instagram" not in self.cfg.platforms:
                pass
            elif r.status == "held":
                bad.append(f"held: {r.name} was not posted: {r.meta.get('held')}")
            elif r.status == "scheduled" and self._late(r) and not any(
                    i.reel == r.name and i.platform == "instagram" and i.state == "live" for i in items):
                bad.append(f"missed: {r.name} was due {self.fmt(r.ig_time)} and is not live")
            if "youtube" not in self.cfg.platforms or r.yt.get("id") in skip:
                continue
            if r.yt.get("id"):
                found = on_youtube.get(r.yt["id"])
                if not found:
                    bad.append(f"missing: {r.name}'s video {r.yt['id']} is not on the channel "
                               f"(deleted by hand? run `cancel` to clear it, or `schedule` to upload it again)")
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

    # ---------- changing ----------

    def _pick(self, platforms):
        """The platforms to act on: what was asked for, else every one in use."""
        off = set(platforms or ()) - set(self.cfg.platforms)
        if off:
            raise ReelqueueError(f"{', '.join(off)} is not in `platforms` in reelqueue.toml")
        return tuple(platforms or self.cfg.platforms)

    def schedule(self, name, at, platforms=None, allow=False):
        """Book a reel at `at` on each platform. Everything is checked on all of them before anything changes."""
        reel, platforms = self.store.get(name), self._pick(platforms)
        self._guard_time(at)
        bad = media.problems(reel, self.cfg.check_media, platforms,
                             self.cfg.instagram.get("max_hashtags", 5))
        if bad:
            raise ReelqueueError(f"{name} is not ready:\n  - " + "\n  - ".join(bad))
        items = self.sync(platforms)
        before = copy.deepcopy(reel.meta)
        try:
            if "instagram" in platforms:
                self._check_instagram(reel)
            if "youtube" in platforms:
                self._check_youtube(reel, items)
            for p in platforms:
                self._guard_day(items, reel, p, at, allow)
            if "instagram" in platforms:
                self._book_instagram(reel, at)
        except Exception:
            reel.meta = before
            raise
        if "instagram" in platforms:
            self.log(f"{name}: instagram {self.fmt(at)}")
        if "youtube" in platforms:
            try:
                self._book_youtube(reel, items, at)
            except ReelqueueError as e:
                if "instagram" in platforms:
                    raise ReelqueueError(f"{name} is booked on Instagram, but YouTube failed: {e}\n"
                                         "Fix that, then run the same command with --platform youtube") from e
                raise
            self.log(f"{name}: youtube {self.fmt(at)} {reel.yt['url']}")
            if "instagram" not in platforms:
                self._refresh()

    def _check_instagram(self, reel):
        if reel.status == "published":
            raise ReelqueueError(f"{reel.name} is already on Instagram: {reel.meta.get('permalink')}")
        if any(norm(i.title) == norm(reel.caption) for i in self.ig.live()):
            raise ReelqueueError(f"a reel with {reel.name}'s exact caption is already live on Instagram")
        for r in self.store.reels.values():
            if r.name != reel.name and r.status == "scheduled" and norm(r.caption) == norm(reel.caption):
                raise ReelqueueError(f"{r.name} is already scheduled with the same caption")

    def _book_instagram(self, reel, at):
        slug = reel.meta.get("slug") or secrets.token_hex(12)
        video, cover = self.host.urls(slug)
        reel.meta.pop("held", None)
        reel.meta.update(status="scheduled", post_at=at.isoformat(), slug=slug, video_url=video, cover_url=cover)
        self._deploy()
        self.host.check(slug)
        self.store.save(reel)

    def _current(self, reel, items):
        return next((i for i in items if i.platform == "youtube" and i.id == reel.yt.get("id")), None)

    def _check_youtube(self, reel, items):
        current = self._current(reel, items)
        if current and current.state != "scheduled":
            raise ReelqueueError(f"{reel.name} is already on YouTube ({current.state}): {reel.yt['url']}")
        copies = [i for i in items if i.platform == "youtube" and i is not current
                  and norm(i.title) == norm(media.youtube_text(reel, self.cfg)[0])]
        if copies:
            raise ReelqueueError(f"YouTube already has a video titled like {reel.name}: "
                                 + ", ".join(f"{i.id} ({i.reel or i.state})" for i in copies)
                                 + ". Delete it, or set a different youtube_title")

    def _book_youtube(self, reel, items, at):
        current = self._current(reel, items)
        if current:  # move the video that is there instead of uploading a second one
            self.yt.move(current.id, at)
            self._record(reel, replace(current, at=at))
            self.store.save(reel)
        else:
            self._upload(reel, at)

    def _deploy(self):
        self.host.deploy(list(self.store.reels.values()))

    def _refresh(self, always=False):
        """Update the site after a change that is already saved. A failure here is only a warning."""
        if self.host and (always or self.host.dashboard):
            try:
                self._deploy()
            except ReelqueueError as e:
                self.log(f"warning: the change is saved, but the site is out of date (run `deploy`): {e}")

    def _upload(self, reel, at):
        title, desc, tags = media.youtube_text(reel, self.cfg)
        vid = self.yt.upload(reel, title, desc, tags, at)
        self._record(reel, Item("youtube", at, "scheduled", title, vid))
        self.store.save(reel)  # before anything else can fail: an unrecorded upload gets uploaded twice
        why = self.yt.set_thumbnail(vid, reel.cover) if reel.cover.exists() else "no cover.png"
        if why:
            self.log(f"{reel.name}: cover not set as YouTube thumbnail: {why}")

    def cancel(self, name, platforms=None, delete_public=False):
        """Take a reel off the schedule. Its YouTube copy is deleted, so it can be booked again cleanly."""
        reel, platforms = self.store.get(name), self._pick(platforms)
        items, did, unhosted = self.sync(platforms), [], False
        if "youtube" in platforms:
            video = self._current(reel, items) if reel.yt.get("id") else None
            if video and video.state == "live" and not delete_public:
                raise ReelqueueError(f"{name} is public on YouTube ({reel.yt['url']}). Deleting loses its views and "
                                     "comments for good; pass --delete-public if you mean it")
            if video and not self.confirm(f"Permanently delete {name} from YouTube ({video.state}, {self.fmt(video.at)})?"):
                raise ReelqueueError("nothing was changed")
            if video:
                self.yt.delete(video.id)
                did.append(f"deleted {video.id} from YouTube")
            elif reel.yt:
                did.append("cleared a YouTube video that was already gone")
            if reel.meta.pop("youtube", None):
                self.store.save(reel)
        if "instagram" in platforms:
            if reel.status in ("scheduled", "held"):
                for k in ("post_at", "slug", "video_url", "cover_url", "held"):
                    reel.meta.pop(k, None)
                reel.meta["status"] = "draft"
                self.store.save(reel)
                did.append("taken off the Instagram schedule")
                unhosted = True
            elif reel.status == "published":
                self.log(f"{name} is live on Instagram; delete it in the app if you want it gone: {reel.meta.get('permalink')}")
        self.log(f"{name}: " + ("; ".join(did) or "nothing to cancel"))
        if did:
            self._refresh(always=unhosted)

    def shift(self, name, days=1, platforms=None, allow=False):
        """Move one reel and every later one by `days`, on each platform where it is still upcoming."""
        self.store.get(name)
        platforms = self._pick(platforms)
        if not days:
            raise ReelqueueError("--days cannot be 0")
        items = self.sync(platforms)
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
        self._refresh(always="instagram" in plans)  # the timer reads the times from the site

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
