"""The one clock of the shared code and the domains (194, plan G-tidy R2).

Plain-language summary: every record of when something happened is written in UTC, to the second, in one form
(`2026-10-21T18:09:02+00:00`). Each module used to carry its own two-line helper for it; now they all read this one.
A module keeps its own `_now` name for it (`from jav.core.clock import utc_stamp as _now`), so a test can still stop the
clock of that one module. Names a person reads beside the machine's own clock (the backup's folders and times, the
files of a measurement) stay in local time; so does the email receiver's download time, which this step leaves as
it was. 281 (D1): the day a document prints as its date (the offer's, the quote's) is the local calendar day of its
stored UTC time (`local_day`), so an approval shortly before or after midnight is dated the day it was made.

- `utc_now()`, `utc_stamp()`: the current moment in UTC, and as the stored ISO text;
- `local_day(stamp=None, tz=None)`: the local day (`YYYY-MM-DD`) of an ISO time stamp, of now when it is omitted;
- `parse_stamp(stamp)` (292): a stored ISO time stamp as a moment in time, for comparing.
"""

from __future__ import annotations

from datetime import date, datetime, timezone, tzinfo


def utc_now() -> datetime:
    """The current moment, in UTC."""
    return datetime.now(timezone.utc)


def utc_stamp() -> str:
    """The current moment in UTC as an ISO text to the second: the form every stored time uses."""
    return utc_now().isoformat(timespec="seconds")


def local_day(stamp: str | None = None, tz: tzinfo | None = None) -> str:
    """The calendar day (`YYYY-MM-DD`) an ISO time stamp falls on in the machine's local zone (`tz` names another
    one); the current moment's when `stamp` is None. A stamp without an offset is read as UTC, the form every stored
    time has. A date alone is already a day and stays the day it names (read as UTC midnight, it would move to the day
    before west of UTC). A text that is no ISO date or time stamp raises `ValueError`."""
    if stamp is not None and len(stamp) == 10:
        return date.fromisoformat(stamp).isoformat()
    moment = utc_now() if stamp is None else parse_stamp(stamp)
    return moment.astimezone(tz).date().isoformat()


def parse_stamp(stamp: str) -> datetime:
    """292: a stored ISO time stamp as a moment in time; one without an offset is read as UTC, the form every stored
    time has, so stamps of either form compare. A text that is no ISO time stamp raises `ValueError`."""
    moment = datetime.fromisoformat(stamp)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


__all__ = ["local_day", "parse_stamp", "utc_now", "utc_stamp"]
