import argparse
import json
import re
import sys
from datetime import datetime
from importlib.resources import files
from pathlib import Path

from . import adapters, config, demo
from .adapters.fake import seeded
from .config import PLATFORMS
from .engine import Engine
from .errors import ReelqueueError
from .gitsync import Git
from .store import Store

CHANGES = ("schedule", "cancel", "shift", "sync", "post-due", "deploy", "dashboard-setup")


def table(rows, tz):
    print(f"\n{'date':<16}{'time':<7}{'platform':<11}{'state':<11}{'reel':<20}title")
    for i in rows:
        at = i.at.astimezone(tz) if i.at else None
        print(f"{at.strftime('%a %d %b %Y') if at else '-':<16}{at.strftime('%H:%M') if at else '-':<7}"
              f"{i.platform:<11}{i.state:<11}{(i.reel or '(not tracked)')[:19]:<20}{i.title[:50]}")


def report(engine, everything=True):
    """Print the per-day table and problems. Returns the problems."""
    rows, bad = engine.verify()
    if not everything:
        rows = [i for i in rows if i.state != "live" or not i.at or (engine.now() - i.at).days < 14]
    table(rows, engine.tz)
    print("\n" + ("\n".join(f"PROBLEM  {b}" for b in bad) if bad else "OK: no clashes, no duplicates"))
    return bad


def init(target: Path, platform=None):
    src = files("reelqueue") / "templates"
    wanted = (platform,) if platform else PLATFORMS
    for name, dest in (("reelqueue.toml", "reelqueue.toml"), ("env.example", ".env.example"), ("gitignore", ".gitignore"),
                       ("post-due.yml", ".github/workflows/post-due.yml"), ("post.json", "reels/example/post.json")):
        if name == "post-due.yml" and "instagram" not in wanted:
            continue  # YouTube publishes by itself
        out = target / dest
        if out.exists():
            print(f"kept    {dest} (already there)")
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        text = (src / name).read_text(encoding="utf-8")
        if name == "reelqueue.toml":
            text = text.replace('platforms = ["instagram", "youtube"]', f"platforms = {json.dumps(list(wanted))}")
        out.write_text(text, encoding="utf-8")
        print(f"created {dest}")


def ask(question):
    if not sys.stdin.isatty():
        raise ReelqueueError(f"{question} Needs a yes: run it in a terminal or pass --yes")
    return input(f"{question} [y/N] ").strip().lower() == "y"


def parser():
    p = argparse.ArgumentParser(prog="reelqueue", description="Schedule short videos to Instagram Reels, YouTube Shorts or both.")
    p.add_argument("--dry", action="store_true", help="show what would happen: fake platforms, nothing saved or sent")
    p.add_argument("-C", dest="dir", type=Path, default=Path("."), help="content folder (default: here)")
    s = p.add_subparsers(dest="cmd", required=True, metavar="command")
    a = s.add_parser("init", help="create the config, workflow and an example reel here")
    a.add_argument("--platform", choices=PLATFORMS, help="set up for one platform only (default: both)")
    s.add_parser("auth", help="sign in to YouTube once; saves the refresh token to .env")
    s.add_parser("demo", help="play a week of posting on fake platforms")
    a = s.add_parser("schedule", help='give a reel a time: schedule NAME "2030-01-31 19:00"')
    a.add_argument("reel")
    a.add_argument("when", help='"YYYY-MM-DD HH:MM" in the configured timezone')
    a.add_argument("--platform", choices=PLATFORMS, help="only this one (default: every platform in reelqueue.toml)")
    a.add_argument("--allow-same-day", action="store_true")
    a = s.add_parser("cancel", help="unschedule a reel; deletes its YouTube copy")
    a.add_argument("reel")
    a.add_argument("--platform", choices=PLATFORMS, help="only this one")
    a.add_argument("--yes", action="store_true", help="do not ask before deleting")
    a.add_argument("--delete-public", action="store_true", help="also delete a video that is already public")
    a = s.add_parser("shift", help="move a reel and every later one")
    a.add_argument("reel")
    a.add_argument("--days", type=int, default=1, help="default 1; negative moves earlier")
    a.add_argument("--platform", choices=PLATFORMS, help="only this one (default: wherever it is upcoming)")
    a.add_argument("--allow-same-day", action="store_true")
    s.add_parser("list", help="every reel, from local files only")
    a = s.add_parser("verify", help="read the platforms; exit 1 on clashes or duplicates")
    a.add_argument("--all", action="store_true", help="include posts older than two weeks in the table")
    s.add_parser("sync", help="bring post.json in line with the platforms")
    s.add_parser("deploy", help="rebuild the hosted site and dashboard")
    s.add_parser("dashboard-setup", help="set up the dashboard and timer on Cloudflare; run again after changing a secret")
    s.add_parser("post-due", help="(cron) publish one Instagram reel that is due")
    return p


def show_list(store, tz):
    print(f"{'reel':<20}{'instagram':<30}{'youtube':<18}caption")
    t = lambda x: x.astimezone(tz).strftime("%Y-%m-%d %H:%M") if x else "-"
    for r in sorted(store.reels.values(), key=lambda r: (min([x.timestamp() for x in (r.ig_time, r.yt_time) if x], default=1e12), r.name)):
        print(f"{r.name[:19]:<20}{(r.status + (' ' + t(r.ig_time) if r.ig_time else '') if r.status != 'draft' else '-'):<30}{t(r.yt_time):<18}"
              f"{(r.caption.splitlines() or [''])[0][:50]}")


def when(text, tz):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", text):
        raise ReelqueueError('write the time as "YYYY-MM-DD HH:MM"')
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except ValueError as e:
        raise ReelqueueError(str(e)) from None


def run(a) -> int:
    if a.cmd == "init":
        if a.dry:
            raise ReelqueueError("init has no dry run; it never overwrites files")
        return init(a.dir, a.platform) or 0
    if a.cmd == "demo":
        return demo.run(report) or 0
    cfg = config.load(a.dir)
    if a.cmd == "auth":
        from .adapters.youtube import authorise
        return authorise(cfg.root) or 0
    store = Store(cfg.reels, dry=a.dry)
    if a.cmd == "list":
        return show_list(store, cfg.timezone) or 0

    git = Git(cfg.root) if cfg.git_sync and not a.dry and a.cmd in CHANGES else None
    if git:
        git.pull()
        store.reload()
    now = lambda: datetime.now(cfg.timezone)
    host, ig, yt = seeded(store, now) if a.dry else adapters.build(cfg)
    e = Engine(cfg, store, host, ig, yt, now, confirm=(lambda q: True) if a.dry or getattr(a, "yes", False) else ask)
    if a.dry:
        print("dry run: based on local files only, nothing is saved or sent")
    if a.cmd == "verify":
        return 1 if report(e, a.all) else 0

    platforms = (a.platform,) if getattr(a, "platform", None) else None
    ok = True
    try:
        if a.cmd == "schedule":
            e.schedule(a.reel, when(a.when, cfg.timezone), platforms, a.allow_same_day)
        elif a.cmd == "cancel":
            e.cancel(a.reel, platforms, a.delete_public)
        elif a.cmd == "shift":
            e.shift(a.reel, a.days, platforms, a.allow_same_day)
        elif a.cmd == "sync":
            e.sync()
        elif a.cmd in ("deploy", "dashboard-setup") and not host:
            raise ReelqueueError("there is no site to deploy: turn on [dashboard] first")
        elif a.cmd == "deploy":
            host.deploy(list(store.reels.values()))
        elif a.cmd == "dashboard-setup":
            if a.dry:
                raise ReelqueueError("dashboard-setup has no dry run")
            host.setup(list(store.reels.values()))
        elif a.cmd == "post-due":
            ok = e.post_due()
    finally:
        # even after a failure: whatever did happen on a platform must reach the repo
        if git and store.touched:
            paths = set(store.touched)
            if a.cmd == "schedule":
                paths |= {f for f in (store.get(a.reel).video, store.get(a.reel).cover) if f.exists()}
            git.save(paths, f"reelqueue {a.cmd} {getattr(a, 'reel', '')}".strip())
    if a.cmd in ("schedule", "cancel", "shift"):
        report(e, everything=False)
    return 0 if ok else 1


def main(argv=None) -> int:
    try:
        return run(parser().parse_args(argv))
    except ReelqueueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
