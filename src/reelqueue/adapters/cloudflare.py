"""Host scheduled reels on Cloudflare Pages, so Instagram can fetch them with your laptop off."""
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from ..errors import ReelqueueError

MAX_BYTES = 25 * 1024 * 1024  # Pages rejects larger files


class CloudflarePages:
    def __init__(self, cfg):
        self.project = cfg.hosting.get("project")
        if not self.project:
            raise ReelqueueError("set [hosting] project in reelqueue.toml")
        self.base = cfg.hosting.get("url", f"https://{self.project}.pages.dev").rstrip("/")
        self.wrangler = cfg.hosting.get("wrangler", "wrangler@4")

    def urls(self, slug):
        return f"{self.base}/{slug}/reel.mp4", f"{self.base}/{slug}/cover.png"

    def deploy(self, reels):
        """A Pages deploy replaces the whole site, so it must hold every scheduled reel."""
        for r in reels:
            for f in (r.video, r.cover):
                if not f.exists():
                    raise ReelqueueError(f"{f} is missing here; deploying now would take {r.name} offline before it posts")
                if f.stat().st_size > MAX_BYTES:
                    raise ReelqueueError(f"{f} is over Cloudflare Pages' 25 MB limit; export it smaller")
        with tempfile.TemporaryDirectory(prefix="reelqueue-") as tmp:
            out = Path(tmp)
            (out / "index.html").write_text("<!doctype html><title>Nothing here</title>")
            (out / "_headers").write_text("/*\n  X-Robots-Tag: noindex\n")
            for r in reels:
                d = out / r.meta["slug"]
                d.mkdir()
                shutil.copy(r.video, d / "reel.mp4")
                shutil.copy(r.cover, d / "cover.png")
            try:
                subprocess.run(["npx", "-y", self.wrangler, "pages", "deploy", str(out), "--project-name", self.project,
                                "--branch", "main", "--commit-dirty=true"], check=True)
            except FileNotFoundError:
                raise ReelqueueError("npx not found; install Node.js to deploy to Cloudflare Pages") from None
            except subprocess.CalledProcessError:
                raise ReelqueueError("the Cloudflare Pages deploy failed (output above)") from None

    def check(self, slug):
        for url, kind in zip(self.urls(slug), ("video/", "image/")):
            for _ in range(20):
                try:
                    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0 reelqueue"})
                    with urllib.request.urlopen(req, timeout=15) as r:
                        # Pages answers unknown paths with the index page and a 200
                        if r.headers.get("Content-Type", "").startswith(kind):
                            break
                except OSError:
                    pass
                time.sleep(3)
            else:
                raise ReelqueueError(f"{url} did not come online")
