"""Adapters talk to the outside world. To add a host or platform, copy the matching
class's public methods; `fake.py` is the smallest working example of each."""
from ..errors import ReelqueueError


def build(cfg):
    """The real (hosting, instagram, youtube) adapters. Hosting is None when nothing needs it:
    YouTube takes the file directly, only Instagram and the dashboard need a site."""
    from .cloudflare import CloudflarePages
    from .instagram import Instagram
    from .youtube import YouTube
    hosts = {"cloudflare-pages": CloudflarePages}
    kind = cfg.hosting.get("adapter", "cloudflare-pages")
    if kind not in hosts:
        raise ReelqueueError(f"unknown hosting adapter {kind!r}; available: {', '.join(hosts)}")
    need_host = "instagram" in cfg.platforms or cfg.dashboard.get("enabled")
    return hosts[kind](cfg) if need_host else None, Instagram(cfg), YouTube(cfg)
