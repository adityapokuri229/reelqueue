"""reelqueue.toml (settings, committed) and .env (secrets, never committed)."""
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import ReelqueueError

FILE = "reelqueue.toml"
PLATFORMS = ("instagram", "youtube")


@dataclass
class Config:
    root: Path
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))
    platforms: tuple = PLATFORMS
    reels_dir: str = "reels"
    check_media: bool = True
    max_late_hours: float = 6
    git_sync: bool = True
    hosting: dict = field(default_factory=dict)
    instagram: dict = field(default_factory=dict)
    youtube: dict = field(default_factory=dict)
    ignore: list = field(default_factory=list)
    dashboard: dict = field(default_factory=dict)
    timer: dict = field(default_factory=dict)

    @property
    def reels(self) -> Path:
        return self.root / self.reels_dir


def load(start: Path) -> Config:
    start = start.resolve()
    for d in (start, *start.parents):
        if (d / FILE).exists():
            break
    else:
        raise ReelqueueError(f"no {FILE} here or in any parent folder; run `reelqueue init` first")
    raw = tomllib.loads((d / FILE).read_text(encoding="utf-8"))
    load_env(d / ".env")
    try:
        tz = ZoneInfo(raw.get("timezone", "UTC"))
    except Exception:
        raise ReelqueueError(f"unknown timezone {raw.get('timezone')!r}; use a name like Asia/Kolkata") from None
    platforms = tuple(raw.get("platforms", PLATFORMS))
    if not platforms or set(platforms) - set(PLATFORMS):
        raise ReelqueueError(f"platforms must list one or both of: {', '.join(PLATFORMS)}")
    return Config(
        root=d, timezone=tz, platforms=platforms,
        reels_dir=raw.get("reels_dir", "reels"),
        check_media=raw.get("check_media", True),
        max_late_hours=raw.get("max_late_hours", 6),
        git_sync=raw.get("git_sync", True),
        hosting=raw.get("hosting", {}), instagram=raw.get("instagram", {}), youtube=raw.get("youtube", {}),
        ignore=raw.get("verify", {}).get("ignore", []),
        dashboard=raw.get("dashboard", {}), timer=raw.get("timer", {}))


def load_env(path: Path):
    """Real environment variables win over .env, so CI secrets are never overridden."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def secret(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise ReelqueueError(f"{name} is not set (put it in .env, or in the GitHub repo secrets)")
    return v
