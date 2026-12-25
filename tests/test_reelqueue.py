import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from reelqueue import cli, rules
from reelqueue.adapters import youtube
from reelqueue.adapters.cloudflare import CloudflarePages
from reelqueue.adapters.fake import FakeHost, FakeInstagram, FakeYouTube
from reelqueue.config import Config
from reelqueue.engine import Engine
from reelqueue.errors import Clash, QuotaReached, ReelqueueError
from reelqueue.rules import Item
from reelqueue.store import Store

TZ = ZoneInfo("Asia/Kolkata")


def at(day, hour=19):
    return datetime(2030, 1, day, hour, tzinfo=TZ)


class Rules(unittest.TestCase):
    def test_shift_moves_later_days_only(self):
        t = {"a": at(1), "b": at(2), "c": at(5)}
        self.assertEqual(rules.shift(t, "b", 1, TZ), {"b": at(3), "c": at(6)})

    def test_shift_separates_two_on_one_day(self):
        self.assertEqual(rules.shift({"a": at(1), "b": at(1), "c": at(2)}, "a", 1, TZ), {"a": at(2), "c": at(3)})

    def test_shift_keeps_clock_time_over_dst(self):
        ny = ZoneInfo("America/New_York")
        moved = rules.move_days(datetime(2030, 3, 9, 19, tzinfo=ny), 1, ny)
        self.assertEqual((moved.hour, moved.day), (19, 10))

    def test_same_day_uses_local_days(self):
        utc = ZoneInfo("UTC")  # 20:00 UTC on the 1st is already the 2nd in India
        items = [Item("youtube", datetime(2030, 1, 1, 20, tzinfo=utc), "live", "x"), Item("youtube", at(2), "live", "y")]
        self.assertEqual(len(rules.same_day(items, TZ)), 1)
        items[0].same_day_ok = True
        self.assertEqual(rules.same_day(items, TZ), [])

    def test_duplicates_ignore_case_spacing_and_platform(self):
        items = [Item("youtube", None, "private", "My  Reel"), Item("youtube", at(1), "live", "my reel"),
                 Item("instagram", at(1), "live", "my reel")]
        self.assertEqual([len(g) for _, _, g in rules.duplicates(items)], [2])


class Flow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(root=Path(tmp.name), timezone=TZ, check_media=False, git_sync=False)
        for n in "abcde":
            self.add(n)
        self.clock = at(1, 9)
        now = lambda: self.clock
        self.log = []
        self.e = Engine(self.cfg, Store(self.cfg.reels), FakeHost(), FakeInstagram(now), FakeYouTube(now), now,
                        self.log.append, lambda q: True)

    def add(self, n, **meta):
        d = self.cfg.reels / n
        d.mkdir(parents=True)
        (d / "final.mp4").write_bytes(b"x")
        (d / "cover.png").write_bytes(b"x")
        (d / "post.json").write_text(json.dumps({"caption": f"Reel {n}\nmore", **meta}))

    def saved(self, n):
        return json.loads((self.cfg.reels / n / "post.json").read_text())

    def book(self, *names, platforms=("youtube",)):
        """Book each a day apart, from the 2nd."""
        for i, n in enumerate(names):
            self.e.schedule(n, at(2 + i), platforms)

    def days(self):
        return {i.reel or i.id: i.at.astimezone(TZ).day for i in self.e._youtube()}

    def test_schedule_books_every_platform_in_use(self):
        self.e.schedule("a", at(2))
        self.assertEqual({i.platform for i in self.e.board() if i.reel == "a"}, {"instagram", "youtube"})
        self.assertEqual(self.e.verify()[1], [])

    def test_too_many_hashtags_stops_instagram_only(self):
        self.e.store.get("a").meta["hashtags"] = ["#t"] * 5
        self.e.store.get("b").meta["hashtags"] = ["#t"] * 6
        self.e.schedule("a", at(2), ("instagram",))
        with self.assertRaisesRegex(ReelqueueError, "6 hashtags"):
            self.e.schedule("b", at(3))
        self.assertFalse([i for i in self.e.board() if i.reel == "b"])
        self.e.schedule("b", at(3), ("youtube",))
        self.cfg.instagram["max_hashtags"] = 6
        self.e.schedule("b", at(3), ("instagram",))

    def test_schedule_on_one_platform_leaves_the_other_alone(self):
        self.e.schedule("a", at(2), ("instagram",))
        self.assertEqual(self.e.yt.videos, {})
        self.e.schedule("b", at(3), ("youtube",))
        self.assertEqual(self.saved("b").get("status", "draft"), "draft")
        self.e.schedule("a", at(5), ("youtube",))  # a different time per platform
        self.assertEqual((self.e.store.get("a").ig_time, self.e.store.get("a").yt_time), (at(2), at(5)))

    def test_single_platform_setup_never_calls_the_other(self):
        self.cfg.platforms = ("youtube",)
        self.e.host = None
        with mock.patch.object(self.e.ig, "live", side_effect=AssertionError("Instagram was called")):
            self.book("a", "b")
            self.e.shift("a", 1)
            self.e.cancel("a")
            self.assertEqual(self.e.verify()[1], [])
            with self.assertRaises(ReelqueueError):
                self.e.schedule("c", at(8), ("instagram",))
        self.cfg.platforms = ("instagram",)
        self.e.host = FakeHost()
        with mock.patch.object(self.e.yt, "items", side_effect=AssertionError("YouTube was called")):
            self.e.schedule("d", at(9))
            self.assertEqual(self.e.verify()[1], [])

    def test_clash_on_one_platform_changes_neither(self):
        self.e.yt.videos["x"] = Item("youtube", at(2, 8), "scheduled", "By hand", "x")
        with self.assertRaises(Clash):
            self.e.schedule("a", at(2))
        self.assertNotIn("post_at", self.saved("a"))
        self.assertEqual(self.e.host.online, {})
        self.e.schedule("a", at(2), allow=True)
        self.assertEqual(self.e.verify()[1], [])

    def test_youtube_failure_keeps_instagram_and_can_be_finished(self):
        with mock.patch.object(self.e.yt, "upload", side_effect=QuotaReached("full")):
            with self.assertRaisesRegex(ReelqueueError, "booked on Instagram"):
                self.e.schedule("a", at(2))
        self.assertEqual(self.saved("a")["status"], "scheduled")
        self.assertNotIn("youtube", self.saved("a"))
        self.e.schedule("a", at(2), ("youtube",))
        self.assertEqual(self.days(), {"a": 2})

    def test_failed_hosting_changes_nothing(self):
        with mock.patch.object(self.e.host, "check", side_effect=ReelqueueError("offline")), self.assertRaises(ReelqueueError):
            self.e.schedule("a", at(2))
        self.assertEqual(self.e.store.get("a").status, "draft")
        self.assertEqual(self.e.yt.videos, {})

    def test_unsaved_upload_is_not_uploaded_twice(self):
        self.book("a")
        del self.e.store.get("a").meta["youtube"]  # a run that died before saving
        with self.assertRaisesRegex(ReelqueueError, "already has a video"):
            self.e.schedule("a", at(5), ("youtube",))
        self.assertEqual(len(self.e.yt.videos), 1)

    def test_two_reels_with_one_title_are_refused(self):
        self.add("f", youtube_title="Reel a")
        self.e.store.reload()
        self.book("a")
        with self.assertRaisesRegex(ReelqueueError, "youtube_title"):
            self.e.schedule("f", at(5), ("youtube",))

    def test_reschedule_moves_both_without_a_second_upload(self):
        self.e.schedule("a", at(2))
        self.e.schedule("a", at(9))
        self.assertEqual(self.days(), {"a": 9})
        self.assertEqual(self.e.store.get("a").ig_time, at(9))
        self.assertEqual(len(self.e.yt.videos), 1)

    def test_cancel_then_book_again_leaves_one_copy(self):
        self.e.schedule("a", at(2))
        self.e.cancel("a")
        self.assertEqual((self.e.yt.videos, self.e.host.online), ({}, {}))
        self.assertEqual(self.saved("a")["status"], "draft")
        self.e.schedule("a", at(3))
        self.assertEqual(self.days(), {"a": 3})

    def test_cancel_one_platform(self):
        self.e.schedule("a", at(2))
        self.e.cancel("a", ("youtube",))
        self.assertEqual(self.e.yt.videos, {})
        self.assertEqual(self.saved("a")["status"], "scheduled")

    def test_deleted_by_hand_is_reported(self):
        self.book("a")
        self.e.yt.videos.clear()
        self.assertIn("missing", self.e.verify()[1][0])
        self.e.cancel("a")
        self.assertEqual(self.e.verify()[1], [])

    def test_cancel_asks_and_protects_public_videos(self):
        self.book("a")
        self.e.confirm = lambda q: False
        with self.assertRaises(ReelqueueError):
            self.e.cancel("a")
        self.clock = at(5)
        self.e.confirm = lambda q: True
        with self.assertRaises(ReelqueueError):
            self.e.cancel("a")
        self.assertEqual(len(self.e.yt.videos), 1)
        self.e.cancel("a", delete_public=True)
        self.assertEqual(self.e.yt.videos, {})

    def test_shift_moves_both_platforms(self):
        self.book("a", "b", platforms=None)
        self.e.shift("a", 1)
        self.assertEqual(self.days(), {"a": 3, "b": 4})
        self.assertEqual([self.e.store.get(n).ig_time.day for n in "ab"], [3, 4])

    def test_shift_moves_every_later_short(self):
        self.book("a", "b", "c")
        self.e.shift("b", 1)
        self.assertEqual(self.days(), {"a": 2, "b": 4, "c": 5})
        self.assertEqual(datetime.fromisoformat(self.saved("c")["youtube"]["publish_at"]), at(5))

    def test_shift_rolls_back_on_failure(self):
        self.book("a", "b", "c")
        before, real = self.days(), self.e.yt.move
        bad = next(i.id for i in self.e._youtube() if i.reel == "a")

        def move(vid, when):
            if vid == bad:
                raise ReelqueueError("no")
            real(vid, when)
        with mock.patch.object(self.e.yt, "move", move), self.assertRaises(ReelqueueError):
            self.e.shift("a", 1)
        self.assertEqual(self.days(), before)

    def test_shift_refuses_to_land_on_untracked_video(self):
        self.book("a")
        self.e.yt.videos["x"] = Item("youtube", at(3), "scheduled", "By hand", "x")
        with self.assertRaises(Clash):
            self.e.shift("a", 1)
        self.assertEqual(self.days()["a"], 2)

    def test_shift_instagram(self):
        self.book("a", "b", "c", platforms=("instagram",))
        self.e.shift("b", 2)
        self.assertEqual([self.e.store.get(n).ig_time.day for n in "abc"], [2, 5, 6])
        hosted = sorted(datetime.fromisoformat(t).day for t in self.e.host.online.values())
        self.assertEqual(hosted, [2, 5, 6])  # the timer reads the hosted times

    def test_verify_flags_clash_and_duplicate(self):
        self.book("a")
        v = self.e.yt.videos["yt-1"]
        self.e.yt.videos["x"] = Item("youtube", v.at, "scheduled", v.title, "x")
        text = "\n".join(self.e.verify()[1])
        self.assertIn("same day", text)
        self.assertIn("duplicate title", text)
        self.cfg.ignore = ["x"]
        self.assertEqual(self.e.verify()[1], [])

    def test_post_due_never_posts_twice(self):
        self.e.schedule("a", at(1))
        self.clock = at(1)
        self.e.ig.publish(self.e.store.get("a"))  # a run that died before saving
        self.e.post_due()
        self.assertEqual(len(self.e.ig.posts), 1)
        self.assertEqual(self.saved("a")["status"], "published")

    def test_post_due_does_not_need_youtube(self):
        self.e.schedule("a", at(1))
        self.clock = at(1)
        with mock.patch.object(self.e.yt, "items", side_effect=ReelqueueError("no secrets")):
            self.assertTrue(self.e.post_due())

    def test_overdue_reels_are_held_not_dumped(self):
        self.book("a", "b", "c", platforms=("instagram",))
        self.clock = at(4, 20)
        self.assertFalse(self.e.post_due())
        self.assertEqual([self.saved(n)["status"] for n in "abc"], ["held", "held", "published"])

    def test_post_due_holds_when_someone_posted_by_hand(self):
        self.e.schedule("a", at(1))
        self.clock = at(1)
        self.e.ig.posts.append(Item("instagram", at(1, 12), "live", "By hand", "x"))
        self.assertFalse(self.e.post_due())
        self.assertEqual(self.saved("a")["status"], "held")

    def test_slipping_past_midnight_does_not_block_the_next_day(self):
        self.e.schedule("a", at(1, 23))
        self.e.schedule("b", at(2))
        self.clock = at(2, 1)
        self.assertTrue(self.e.post_due())
        self.clock = at(2)
        self.assertTrue(self.e.post_due())
        self.assertEqual(self.saved("b")["status"], "published")


class YouTubeApi(unittest.TestCase):
    def test_move_keeps_other_status_fields(self):
        cfg = mock.Mock(youtube={})
        yt = youtube.YouTube(cfg)
        yt._token, calls = "t", []

        def fake(method, url, token=None, **kw):
            calls.append((method, kw))
            return {"items": [{"status": {"privacyStatus": "private", "embeddable": False, "uploadStatus": "processed",
                                          "selfDeclaredMadeForKids": True}}]}, {}
        with mock.patch.object(youtube, "request", fake):
            yt.move("v", at(5))
        method, kw = calls[1]
        self.assertEqual((method, kw["params"]), ("PUT", {"part": "status"}))
        self.assertEqual(kw["body"]["status"], {"privacyStatus": "private", "embeddable": False,
                                                "selfDeclaredMadeForKids": True, "publishAt": "2030-01-05T13:30:00Z"})


class Pages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = Config(root=self.root, timezone=TZ, hosting={"project": "p"}, dashboard={"enabled": True})
        for n, status in (("a", "scheduled"), ("b", "draft")):
            d = self.cfg.reels / n
            d.mkdir(parents=True)
            (d / "final.mp4").write_bytes(b"x")
            (d / "cover.png").write_bytes(b"x")
            (d / "post.json").write_text(json.dumps({"caption": n, "status": status, "slug": "s" + n, "post_at": at(5).isoformat()}))
        self.reels = list(Store(self.cfg.reels).reels.values())

    def build(self):
        out = Path(tempfile.mkdtemp(dir=self.root))
        CloudflarePages(self.cfg).build(self.reels, out)
        return out

    def test_public_file_holds_only_times_of_scheduled_reels(self):
        out = self.build()
        self.assertEqual(json.loads((out / "out/due.json").read_text()), {"reelqueue": 1, "due": [at(5).isoformat()]})
        self.assertTrue((out / "out/sa/reel.mp4").exists())
        self.assertFalse((out / "out/sb").exists())
        self.assertTrue((out / "functions/_middleware.js").exists())
        self.assertEqual(len(json.loads((out / "out/data.json").read_text())["reels"]), 2)

    def test_nothing_private_is_deployed_without_the_dashboard(self):
        self.cfg.dashboard = {}
        self.assertFalse((self.build() / "out/data.json").exists())

    def test_missing_file_stops_the_deploy(self):
        self.reels[0].video.unlink()
        with self.assertRaises(ReelqueueError):
            self.build()

    def test_refuses_to_replace_someone_elses_site(self):
        host = CloudflarePages(self.cfg)
        for pages, ok in (({"/due.json": (200, b'{"reelqueue": 1}')}, True), ({}, True), ({"/": (200, b"")}, False),
                          ({"/due.json": (401, b"")}, False)):
            with mock.patch.object(host, "_fetch", lambda p: pages.get(p, (404, b""))):
                if ok:
                    host._guard_foreign_site()
                else:
                    self.assertRaises(ReelqueueError, host._guard_foreign_site)


class Timer(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_fires_when_due_and_retries_twice(self):
        src = (Path(youtube.__file__).parents[1] / "site/worker.js").read_text()
        out = subprocess.run(["node", "--input-type=module", "-e", src + """
            const d = "2030-01-01T19:00:00+05:30", hits = [];
            for (let m = -10; m < 2880; m += 5) if (shouldFire(d, Date.parse(d) + m * 60000)) hits.push(m);
            console.log(JSON.stringify(hits));"""], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), [0, 15, 60])


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_demo(self):
        code, out = self.run_cli("--dry", "demo")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("refused:"), 1)

    def test_init_then_dry_schedule_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_cli("-C", tmp, "init")[0], 0)
            toml = Path(tmp, "reelqueue.toml")
            toml.write_text(toml.read_text().replace("check_media = true", "check_media = false"))
            post = Path(tmp, "reels/example/post.json")
            for f in ("final.mp4", "cover.png"):
                (post.parent / f).write_bytes(b"x")
            before = post.read_text()
            when = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d 19:00")
            code, out = self.run_cli("--dry", "-C", tmp, "schedule", "example", when)
            self.assertEqual(code, 0, out)
            self.assertIn("scheduled", out)
            self.assertEqual(post.read_text(), before)

    def test_init_for_youtube_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_cli("-C", tmp, "init", "--platform", "youtube")
            self.assertIn('platforms = ["youtube"]', Path(tmp, "reelqueue.toml").read_text())
            self.assertFalse(Path(tmp, ".github").exists())
            self.assertEqual(self.run_cli("--dry", "-C", tmp, "verify")[0], 0)

    def test_change_is_pushed_and_starts_from_the_remote(self):
        from reelqueue.gitsync import Git
        with tempfile.TemporaryDirectory() as tmp:
            git = lambda d, *a: subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@example.test", *a],
                                               check=True, capture_output=True, text=True).stdout
            t = Path(tmp)
            git(t, "init", "-q", "--bare", "-b", "main", "hub")
            for c in ("one", "two"):
                git(t, "clone", "-q", "hub", c)
                git(t / c, "config", "user.name", "t")
                git(t / c, "config", "user.email", "t@example.test")
                if c == "one":
                    (t / "one/f").write_text("1")
                    git(t / c, "add", "f")
                    git(t / c, "commit", "-qm", "f")
                    git(t / c, "push", "-qu", "origin", "HEAD:main")
            (t / "two/g").write_text("2")
            (t / "two/unrelated").write_text("x")
            Git(t / "two").save({t / "two/g"}, "g")
            (t / "one/h").write_text("3")
            Git(t / "one").save({t / "one/h"}, "h")  # remote moved on: must rebase, not fail
            self.assertEqual(set(git(t / "hub", "ls-tree", "--name-only", "main").split()), {"f", "g", "h"})


if __name__ == "__main__":
    unittest.main()
