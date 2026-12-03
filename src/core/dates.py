"""Parsing of the date strings ILIAS renders in its pages."""

from __future__ import annotations

import re
from datetime import date, timedelta

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mär": 3,
    "mrz": 3,
    "mar": 3,
    "apr": 4,
    "mai": 5,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "okt": 10,
    "oct": 10,
    "nov": 11,
    "dez": 12,
    "dec": 12,
}
ABSOLUTE_DATE = re.compile(
    r"(\d{1,2})\.?\s*([A-Za-zÄäÖöÜü]{3,})\.?\s*(\d{4})(?:,\s*(\d{1,2}):(\d{2}))?"
)
RELATIVE_DATE = re.compile(
    r"(heute|today|gestern|yesterday|morgen|tomorrow)(?:,\s*(\d{1,2}):(\d{2}))?",
    re.IGNORECASE,
)
_RELATIVE_OFFSETS = {
    "heute": 0,
    "today": 0,
    "gestern": -1,
    "yesterday": -1,
    "morgen": 1,
    "tomorrow": 1,
}


def parse_ilias_date(text: str, today: date | None = None) -> str:
    """Turn ILIAS dates like '8. Jan 2021, 12:48' into '2021-01-08 12:48'."""
    today = today or date.today()
    match = ABSOLUTE_DATE.search(text)
    if match:
        day, month_name, year, hour, minute = match.groups()
        month = _MONTHS.get(month_name[:3].lower())
        if month is None:
            return ""
        try:
            parsed = date(int(year), month, int(day))
        except ValueError:
            return ""
    else:
        match = RELATIVE_DATE.search(text)
        if not match:
            return ""
        word, hour, minute = match.groups()
        parsed = today + timedelta(days=_RELATIVE_OFFSETS[word.lower()])
    if hour is not None:
        return f"{parsed.isoformat()} {int(hour):02d}:{minute}"
    return parsed.isoformat()
