"""Adapters talk to the outside world. To add a host or platform, copy the matching
class's public methods; `fake.py` is the smallest working example of each."""
from ..errors import ReelqueueError


def build(cfg):
    """The real (hosting, instagram, youtube) adapters for this config."""
    from .cloudflare import CloudflarePages
    from .instagram import Instagram
    from .youtube import YouTube
    hosts = {"cloudflare-pages": CloudflarePages}
    kind = cfg.hosting.get("adapter", "cloudflare-pages")
    if kind not in hosts:
        raise ReelqueueError(f"unknown hosting adapter {kind!r}; available: {', '.join(hosts)}")
    return hosts[kind](cfg), Instagram(cfg), YouTube(cfg)
