"""Cloudflare Pages: hosts scheduled reels so Instagram can fetch them with your laptop off,
plus the optional dashboard and 5-minute timer."""
import json
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from importlib.resources import as_file, files
from pathlib import Path

from .. import media
from ..config import secret
from ..errors import ReelqueueError

MAX_BYTES = 25 * 1024 * 1024  # Pages rejects larger files
COMPAT = "2026-11-01"


class CloudflarePages:
    def __init__(self, cfg):
        self.cfg, self.project = cfg, cfg.hosting.get("project")
        if not self.project:
            raise ReelqueueError("set [hosting] project in reelqueue.toml")
        self.base = cfg.hosting.get("url", f"https://{self.project}.pages.dev").rstrip("/")
        self.worker = f"{self.project}-timer"
        self.dashboard = cfg.dashboard.get("enabled", False)

    def urls(self, slug):
        return f"{self.base}/{slug}/reel.mp4", f"{self.base}/{slug}/cover.png"

    # ---------- the site ----------

    def deploy(self, reels):
        """`reels` is every reel. A deploy replaces the whole site, so all of it is rebuilt each time."""
        self._guard_foreign_site()
        with tempfile.TemporaryDirectory(prefix="reelqueue-") as tmp:
            self.build(reels, Path(tmp))
            self._wrangler("pages", "deploy", "out", "--project-name", self.project, "--branch", "main",
                           "--commit-dirty=true", cwd=tmp)

    def build(self, reels, work: Path):
        """Write out/ (and with the dashboard: functions/ and wrangler.toml) into `work`."""
        out = work / "out"
        out.mkdir()
        scheduled = [r for r in reels if r.status == "scheduled"]
        for r in scheduled:
            for f in (r.video, r.cover):
                if not f.exists():
                    raise ReelqueueError(f"{f} is missing here; deploying now would take {r.name} offline before it posts")
                if f.stat().st_size > MAX_BYTES:
                    raise ReelqueueError(f"{f} is over Cloudflare Pages' 25 MB limit; export it smaller")
            d = out / r.meta["slug"]
            d.mkdir()
            shutil.copy(r.video, d / "reel.mp4")
            shutil.copy(r.cover, d / "cover.png")
        # public, read by the timer: post times and nothing else
        (out / "due.json").write_text(json.dumps({"reelqueue": 1, "due": sorted(r.meta["post_at"] for r in scheduled)}))
        if not self.dashboard:
            (out / "index.html").write_text("<!doctype html><title>Nothing here</title>")
            (out / "_headers").write_text("/*\n  X-Robots-Tag: noindex\n")
            return
        with as_file(files("reelqueue") / "site") as site:
            shutil.copy(site / "index.html", out)
            shutil.copytree(site / "functions", work / "functions")
        (work / "wrangler.toml").write_text(
            f'name = {json.dumps(self.project)}\npages_build_output_dir = "out"\ncompatibility_date = "{COMPAT}"\n\n'
            f'[vars]\nIG_API_VERSION = {json.dumps(self.cfg.instagram.get("api_version", "v27.0"))}\n\n'
            f'[[durable_objects.bindings]]\nname = "LIMITER"\nclass_name = "Limiter"\nscript_name = {json.dumps(self.worker)}\n')
        (out / "thumbs").mkdir()
        (out / "data.json").write_text(json.dumps({
            "title": self.cfg.dashboard.get("title", "Reels"), "timezone": str(self.cfg.timezone),
            "platforms": self.cfg.platforms,
            "reels": [self._entry(r, out / "thumbs" / f"{n}.jpg") for n, r in enumerate(reels)]}, ensure_ascii=False),
            encoding="utf-8")

    def _entry(self, reel, thumb: Path):
        m = reel.meta
        return {"name": reel.name, "status": reel.status, "caption": m.get("caption", "").strip(),
                "hashtags": m.get("hashtags", []), "post_at": m.get("post_at"), "held": m.get("held"),
                "media_id": m.get("media_id"), "duration": media.duration(reel.video),
                "thumb": f"/thumbs/{thumb.name}" if media.thumbnail(reel.cover, thumb) else None,
                "youtube_title": media.youtube_text(reel, self.cfg)[0],
                "youtube": {"id": reel.yt["id"]} if reel.yt.get("id") else None}

    def _guard_foreign_site(self):
        """Never wipe a site that something else put on this project."""
        if self.cfg.hosting.get("overwrite"):
            return
        status, body = self._fetch("/due.json")
        if status == 200 and b'"reelqueue"' in body:
            return
        if status in (200, 401, 403) or self._fetch("/")[0] in (200, 401, 403):
            raise ReelqueueError(f"{self.base} already has a site that reelqueue did not make, and deploying would replace all "
                                 "of it. Use a new Cloudflare Pages project, or set overwrite = true under [hosting]")

    def _fetch(self, path, method="GET"):
        try:
            req = urllib.request.Request(self.base + path, method=method, headers={"User-Agent": "Mozilla/5.0 reelqueue"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, r.read(100_000)
        except urllib.error.HTTPError as e:
            return e.code, b""
        except OSError:  # a new project has no address yet
            return None, b""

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

    # ---------- dashboard and timer ----------

    def setup(self, reels):
        """Deploy the worker, send the secrets to Cloudflare, deploy the site."""
        if not self.dashboard and not self.cfg.timer.get("enabled"):
            raise ReelqueueError("turn on [dashboard] or [timer] in reelqueue.toml first")
        if self.cfg.timer.get("enabled") and "instagram" not in self.cfg.platforms:
            raise ReelqueueError("the timer is only for Instagram; YouTube publishes on time by itself")
        site_secrets = {}
        if self.dashboard:
            names = ["DASH_PASSWORD"]
            if "instagram" in self.cfg.platforms:
                names += ["IG_ACCESS_TOKEN", "IG_USER_ID"]
            if "youtube" in self.cfg.platforms:
                names += ["YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"]
            site_secrets = {n: secret(n) for n in names}
            if len(site_secrets["DASH_PASSWORD"]) < 12:
                raise ReelqueueError("DASH_PASSWORD needs at least 12 characters; the dashboard is on the public internet")
        timer_secrets = {"GH_DISPATCH_TOKEN": secret("GH_DISPATCH_TOKEN")} if self.cfg.timer.get("enabled") else {}
        self._guard_foreign_site()
        with tempfile.TemporaryDirectory(prefix="reelqueue-") as tmp:
            self.build_worker(Path(tmp))
            self._wrangler("deploy", cwd=tmp)
            if timer_secrets:
                self._wrangler("secret", "bulk", cwd=tmp, stdin=json.dumps(timer_secrets))
        if site_secrets:  # before the site: Pages only picks up secrets on the next deploy
            self._wrangler("pages", "secret", "bulk", "--project-name", self.project, stdin=json.dumps(site_secrets))
        self.deploy(reels)

    def build_worker(self, work: Path):
        timer = self.cfg.timer
        if timer.get("enabled") and "/" not in timer.get("repo", ""):
            raise ReelqueueError('set [timer] repo = "owner/name" to your content repo')
        shutil.copyfileobj((files("reelqueue") / "site" / "worker.js").open("rb"), (work / "worker.js").open("wb"))
        (work / "wrangler.toml").write_text(
            f'name = {json.dumps(self.worker)}\nmain = "worker.js"\ncompatibility_date = "{COMPAT}"\nworkers_dev = false\n\n'
            f'[vars]\nSITE = {json.dumps(self.base)}\nREPO = {json.dumps(timer.get("repo", ""))}\n'
            f'BRANCH = {json.dumps(timer.get("branch", "main"))}\n\n'
            f'[triggers]\ncrons = {json.dumps(["*/5 * * * *"] if timer.get("enabled") else [])}\n\n'
            '[[durable_objects.bindings]]\nname = "LIMITER"\nclass_name = "Limiter"\n\n'
            '[[migrations]]\ntag = "v1"\nnew_sqlite_classes = ["Limiter"]\n')

    def _wrangler(self, *args, cwd=None, stdin=None):
        cmd = ["npx", "-y", self.cfg.hosting.get("wrangler", "wrangler@4"), *args]
        try:
            subprocess.run(cmd, check=True, cwd=cwd, input=stdin, text=True)
        except FileNotFoundError:
            raise ReelqueueError("npx not found; install Node.js to use Cloudflare") from None
        except subprocess.CalledProcessError:
            raise ReelqueueError(f"wrangler {' '.join(args[:2])} failed (output above)") from None
