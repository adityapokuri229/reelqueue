"""A week of posting in a temporary folder, with fake platforms and a fake clock."""
import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .adapters.fake import FakeHost, FakeInstagram, FakeYouTube
from .config import Config
from .engine import Engine
from .errors import ReelqueueError
from .store import Store


def run(show):
    tz = ZoneInfo("Asia/Kolkata")
    clock = {"now": datetime(2030, 1, 7, 9, 0, tzinfo=tz)}
    now = lambda: clock["now"]
    with tempfile.TemporaryDirectory(prefix="reelqueue-demo-") as tmp:
        cfg = Config(root=Path(tmp), timezone=tz, check_media=False, git_sync=False)
        for n in range(1, 5):
            d = cfg.reels / f"reel-{n}"
            d.mkdir(parents=True)
            (d / "final.mp4").write_bytes(b"demo")
            (d / "cover.png").write_bytes(b"demo")
            (d / "post.json").write_text(json.dumps({"caption": f"Demo reel number {n}", "hashtags": ["#demo"]}))
        e = Engine(cfg, Store(cfg.reels), FakeHost(), FakeInstagram(now), FakeYouTube(now), now, confirm=lambda q: True)

        def step(text):
            print(f"\n## {text}")

        def refused(call, *a, **k):
            try:
                call(*a, **k)
            except ReelqueueError as err:
                print(f"refused: {err}")
            else:
                raise AssertionError("the guard did not fire")

        step("Schedule three reels, one a day")
        for n in range(1, 4):
            e.schedule(f"reel-{n}", datetime(2030, 1, 6 + n, 19, tzinfo=tz))
        step("Try to add a fourth on a day that is taken")
        refused(e.schedule, "reel-4", datetime(2030, 1, 8, 18, tzinfo=tz))
        step("Three days pass: the 15-minute cron posts to Instagram, then the queue fills YouTube")
        end = clock["now"] + timedelta(days=2, hours=11)
        while clock["now"] < end:
            clock["now"] += timedelta(minutes=15)
            due = [r for r in e.store.reels.values() if r.status == "scheduled" and r.ig_time <= now()]
            if due:
                e.post_due()
        e.queue()
        show(e)
        step("Add a Short by hand on a day the queue already filled (the original incident)")
        refused(e.schedule, "reel-4", datetime(2030, 1, 11, 12, tzinfo=tz), "youtube")
        step("Shift the second Short by a day: every later one moves too")
        e.shift("reel-2", 1, ("youtube",))
        step("Cancel the last one, then run the queue again: it is not re-uploaded")
        e.cancel("reel-3")
        e.queue()
        step("Final state")
        assert not show(e), "the demo should end with no problems"
