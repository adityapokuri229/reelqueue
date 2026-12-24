class ReelqueueError(Exception):
    """Something the user can act on. The CLI prints it without a traceback."""


class Clash(ReelqueueError):
    """The day already has a post on that platform."""


class QuotaReached(ReelqueueError):
    """The platform refuses more uploads for now."""
