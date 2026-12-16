"""
US federal holidays (5 U.S.C. 6103), as observed by federal offices.

Used when settings.toml has holidays = "us-federal": the scan then skips these days as well as
weekends. Listings posted on a skipped day are picked up by the next run, because the fetch
window always starts where the last successful run ended.

Observed-date rule: a holiday on a Saturday is observed on the Friday before, one on a
Sunday on the Monday after. New Year's Day on a Saturday is therefore observed on
31 December of the previous year.

Not covered: one-off closures declared by executive order (for example an extra day at
Christmas), and Inauguration Day, which applies only to the Washington DC area.
"""

from datetime import date, timedelta


def _nth_weekday(year, month, weekday, n):
    """n-th given weekday (Mon=0) of a month; n=-1 for the last one."""
    if n > 0:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d):
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def federal_holidays(year):
    """Return {observed date: name} for holidays observed in the given calendar year."""
    days = {
        _observed(date(year, 1, 1)): "New Year's Day",
        _nth_weekday(year, 1, 0, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, 0, 3): "Washington's Birthday",
        _nth_weekday(year, 5, 0, -1): "Memorial Day",
        _observed(date(year, 6, 19)): "Juneteenth",
        _observed(date(year, 7, 4)): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        _nth_weekday(year, 10, 0, 2): "Columbus Day",
        _observed(date(year, 11, 11)): "Veterans Day",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving Day",
        _observed(date(year, 12, 25)): "Christmas Day",
    }
    # Next year's New Year's Day falls on 31 Dec of this year when 1 Jan is a Saturday.
    nxt = _observed(date(year + 1, 1, 1))
    if nxt.year == year:
        days[nxt] = "New Year's Day"
    return {d: name for d, name in days.items() if d.year == year}


def holiday_name(d):
    """Name of the federal holiday observed on date d, or None."""
    return federal_holidays(d.year).get(d)
