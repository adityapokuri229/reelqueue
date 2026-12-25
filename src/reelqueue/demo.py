"""A week of posting in a temporary folder, with fake platforms and a fake clock."""
import json
import tempfile
from datetime import datetime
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

        step("Book two reels on both platforms, and one on YouTube only")
        for n in (1, 2):
            e.schedule(f"reel-{n}", datetime(2030, 1, 6 + n, 19, tzinfo=tz))
        e.schedule("reel-3", datetime(2030, 1, 9, 12, tzinfo=tz), ("youtube",))
        step("Try to add a fourth on a day that is taken")
        refused(e.schedule, "reel-4", datetime(2030, 1, 8, 9, tzinfo=tz))
        step("That evening the first reel goes out on both")
        clock["now"] = datetime(2030, 1, 7, 19, 5, tzinfo=tz)
        e.post_due()
        show(e)
        step("Shift the second reel by a day: later ones move too, on each platform")
        e.shift("reel-2", 1)
        step("Cancel it, then book it again: the old video is gone, so there is no duplicate")
        e.cancel("reel-2")
        e.schedule("reel-2", datetime(2030, 1, 12, 19, tzinfo=tz))
        step("Final state")
        assert not show(e), "the demo should end with no problems"
