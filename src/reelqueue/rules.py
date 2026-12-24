"""The scheduling rules. Pure functions: no network, no files."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta


@dataclass
class Item:
    """One post on one platform, live or upcoming."""
    platform: str  # "instagram" | "youtube"
    at: datetime | None
    state: str  # "scheduled" | "live" | "private" (on YouTube with no publish time)
    title: str
    id: str = ""
    reel: str = ""
    same_day_ok: bool = False


def norm(title: str) -> str:
    return " ".join((title or "").split()).casefold()


def on_day(items: list[Item], platform: str, day: date, tz, ignore_reel: str = "", ignore_id: str = "") -> list[Item]:
    return [i for i in items if i.platform == platform and i.at and i.at.astimezone(tz).date() == day
            and not (ignore_reel and i.reel == ignore_reel) and not (ignore_id and i.id == ignore_id)]


def next_slot(earliest: date, taken: set[date], slot: time, tz) -> datetime:
    """First day from `earliest` on that has nothing yet."""
    day = earliest
    while day in taken:
        day += timedelta(days=1)
    return datetime.combine(day, slot, tzinfo=tz)


def move_days(at: datetime, days: int, tz) -> datetime:
    """Move by calendar days, keeping the local clock time across daylight-saving changes."""
    local = at.astimezone(tz)
    return datetime.combine(local.date() + timedelta(days=days), local.time(), tzinfo=tz)


def shift(times: dict[str, datetime], name: str, days: int, tz) -> dict[str, datetime]:
    """New times for `name` and everything on later days. Anything else on `name`'s own day
    stays put, so shifting one of two clashing posts separates them."""
    start = times[name].astimezone(tz).date()
    return {n: move_days(t, days, tz) for n, t in times.items() if n == name or t.astimezone(tz).date() > start}


def same_day(items: list[Item], tz) -> list[tuple[str, date, list[Item]]]:
    """Days with more than one post on a platform, unless one of them was explicitly allowed."""
    days = defaultdict(list)
    for i in items:
        if i.at:
            days[(i.platform, i.at.astimezone(tz).date())].append(i)
    return [(p, d, g) for (p, d), g in sorted(days.items()) if len(g) > 1 and not any(i.same_day_ok for i in g)]


def duplicates(items: list[Item]) -> list[tuple[str, str, list[Item]]]:
    """Items on one platform that share a title."""
    titles = defaultdict(list)
    for i in items:
        if norm(i.title):
            titles[(i.platform, norm(i.title))].append(i)
    return [(p, g[0].title, g) for (p, _), g in sorted(titles.items()) if len(g) > 1]
