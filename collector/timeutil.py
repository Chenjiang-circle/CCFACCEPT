"""Timezone and date parsing helpers (Python 3.8 compatible, no zoneinfo)."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Tuple

BEIJING = timezone(timedelta(hours=8), "UTC+8")

_UTC_RE = re.compile(r"^UTC\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.I)
_DT_RE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?\s*$")


def _nth_sunday(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    first_sunday = d + timedelta(days=(6 - d.weekday()) % 7)
    return first_sunday + timedelta(weeks=n - 1)


def _us_pacific_offset(local: datetime) -> timedelta:
    """US Pacific time: DST from 2nd Sunday of March 02:00 to 1st Sunday of November 02:00."""
    start = datetime.combine(_nth_sunday(local.year, 3, 2), datetime.min.time()) + timedelta(hours=2)
    end = datetime.combine(_nth_sunday(local.year, 11, 1), datetime.min.time()) + timedelta(hours=2)
    naive = local.replace(tzinfo=None)
    return timedelta(hours=-7) if start <= naive < end else timedelta(hours=-8)


def tz_offset(name: Optional[str], local: datetime) -> Optional[timedelta]:
    """Return the UTC offset of a CCFDDL timezone name at a local wall-clock time.

    Returns None for an unrecognised name so the caller can mark the date as uncertain.
    """
    if name is None:
        return None
    n = str(name).strip()
    upper = n.upper()
    if upper in ("AOE", "ANYWHERE ON EARTH"):
        return timedelta(hours=-12)
    if upper in ("UTC", "GMT", "Z"):
        return timedelta(0)
    if upper in ("PT", "PST", "PDT", "PACIFIC"):
        return _us_pacific_offset(local)
    m = _UTC_RE.match(n)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        minutes = int(m.group(2)) * 60 + int(m.group(3) or 0)
        return timedelta(minutes=sign * minutes)
    return None


def parse_source_datetime(value, tz_name: Optional[str]) -> Tuple[Optional[str], str]:
    """Parse a CCFDDL date string.

    Returns (utc_iso, status) where status is one of:
      'published' - parsed successfully
      'tbd'       - source says TBD
      'missing'   - empty / absent
      'invalid'   - present but unparseable, or unknown timezone
    """
    if value is None:
        return None, "missing"
    if isinstance(value, datetime):
        text = value.strftime("%Y-%m-%d %H:%M:%S")
    elif isinstance(value, date):
        text = value.strftime("%Y-%m-%d") + " 23:59:59"
    else:
        text = str(value).strip().strip("'\"")
    if not text:
        return None, "missing"
    if text.upper() == "TBD":
        return None, "tbd"
    m = _DT_RE.match(text)
    if not m:
        return None, "invalid"
    y, mo, d, hh, mm, ss = m.groups()
    try:
        local = datetime(int(y), int(mo), int(d), int(hh or 23), int(mm or 59), int(ss or 59))
    except ValueError:
        return None, "invalid"
    off = tz_offset(tz_name, local)
    if off is None:
        return None, "invalid"
    aware = local.replace(tzinfo=timezone(off))
    return to_iso(aware), "published"


def to_iso(dt: datetime) -> str:
    """Serialise an aware datetime as UTC ISO-8601 with a trailing Z (sortable as text)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def now_iso() -> str:
    return to_iso(datetime.now(timezone.utc))
