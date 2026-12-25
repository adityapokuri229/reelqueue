"""One folder per reel: final.mp4, cover.png, post.json. post.json is the only state."""
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .errors import ReelqueueError


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", s).replace("Z", "+00:00"))


@dataclass
class Reel:
    name: str
    folder: Path
    meta: dict

    @property
    def video(self) -> Path:
        return self.folder / "final.mp4"

    @property
    def cover(self) -> Path:
        return self.folder / "cover.png"

    @property
    def status(self) -> str:
        """Where the reel stands on Instagram. YouTube keeps its own state under `youtube`."""
        return self.meta.get("status", "draft")

    @property
    def caption(self) -> str:
        """Caption exactly as posted on Instagram."""
        tags = " ".join(self.meta.get("hashtags", []))
        return self.meta.get("caption", "").strip() + (f"\n\n{tags}" if tags else "")

    @property
    def yt(self) -> dict:
        return self.meta.get("youtube") or {}

    @property
    def ig_time(self) -> datetime | None:
        """The slot the reel was given; the actual post time only if it had no slot."""
        s = self.meta.get("post_at") or self.meta.get("published_at")
        return parse_time(s) if s and self.status in ("scheduled", "published") else None

    @property
    def yt_time(self) -> datetime | None:
        s = self.yt.get("publish_at") or self.yt.get("published_at")
        return parse_time(s) if s else None

    def allows_same_day(self, platform: str) -> bool:
        return platform in self.meta.get("allow_same_day", [])


class Store:
    def __init__(self, reels_dir: Path, dry: bool = False):
        self.dir, self.dry = reels_dir, dry
        self.touched: set[Path] = set()
        self.reload()

    def reload(self):
        self.reels: dict[str, Reel] = {}
        for f in sorted(self.dir.glob("*/post.json")):
            try:
                meta = json.loads(f.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise ReelqueueError(f"{f} is not valid JSON: {e}") from None
            self.reels[f.parent.name] = Reel(f.parent.name, f.parent, meta)

    def get(self, name: str) -> Reel:
        if name not in self.reels:
            raise ReelqueueError(f"no reel called {name!r} (needs {self.dir / name}/post.json)")
        return self.reels[name]

    def save(self, reel: Reel):
        if self.dry:
            return
        f = reel.folder / "post.json"
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(reel.meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, f)
        self.touched.add(f)
