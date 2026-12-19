"""The date a note is about, for filtering and for "latest" questions.

In order: a ``date`` or ``created`` in the frontmatter; a date in the file
name (``2026-11-04 notes``, a daily ``0122`` or a weekly ``1116-1120``, whose
year comes from when the file was last changed); otherwise the day the file
was last changed.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Mapping
from typing import Any

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_MONTH_DAY = re.compile(r"^(\d{2})(\d{2})(?:-\d{4})?(?!\d)")

#: Frontmatter keys that say when a note is from, most specific first.
DATE_KEYS = ("date", "created")


def _valid(year: int, month: int, day: int) -> datetime.date | None:
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def note_date(stem: str, frontmatter: Mapping[str, Any], mtime: float) -> str:
    """The note's date as YYYY-MM-DD."""
    for key in DATE_KEYS:
        m = _ISO.match(str(frontmatter.get(key) or ""))
        if m and (d := _valid(*map(int, m.groups()))):
            return d.isoformat()

    m = _ISO.search(stem)
    if m and (d := _valid(*map(int, m.groups()))):
        return d.isoformat()

    changed = datetime.date.fromtimestamp(mtime)
    m = _MONTH_DAY.match(stem)
    if m and (d := _valid(changed.year, int(m.group(1)), int(m.group(2)))):
        # A note can't be about a day well after it was last written: a
        # "1228" note last changed in January belongs to the year before.
        if d > changed + datetime.timedelta(days=7):
            d = _valid(changed.year - 1, d.month, d.day) or d
        return d.isoformat()

    return changed.isoformat()
