"""
The funding sources, and how each is fetched by whole days.

Each source is live, trial or off ([sources] in settings.toml). `scan.py fetch` runs the live
ones and `scan.py trial-fetch` the trial ones. Each keeps a state file with the same fields:
"covered" says how far each source has been fetched without a gap, and "samgov_last_day" the same
for SAM.gov, which is fetched one whole day at a time.
"""

from datetime import date, timedelta, timezone

from common import env, local_now
from settings import SOURCE_NAMES

NAMES = SOURCE_NAMES
LABELS = {"reliefweb": "ReliefWeb", "grantsgov": "Grants.gov", "worldbank": "World Bank", "undp": "UNDP",
          "samgov": "SAM.gov"}
# Sources that give only a posting date, so their windows overlap by a day and rely on the seen keys.
DAY_SOURCES = ("worldbank", "undp", "samgov")
DAY_LABELS = {LABELS[n] for n in DAY_SOURCES}

FIRST_RUN_LOOKBACK_DAYS = 3
MAX_LOOKBACK_DAYS = 7
SAM_KEY_WARN_DAYS = 80


def label_of(source_type):
    """'ReliefWeb consultancy' and 'ReliefWeb tender' -> 'ReliefWeb'; the others are unchanged."""
    return "ReliefWeb" if (source_type or "").startswith("ReliefWeb") else source_type


def _day(iso):
    return date.fromisoformat(iso)


def covered_until(previous, since, until, now):
    """How far a source has been fetched without a gap, once this run is saved.

    Never later than `now`: a back-fill with an end date in the future has not seen what is still to
    be posted. A back-fill (--since) that starts after `previous` leaves a gap, so it does not move
    the mark: the next run still fetches the days in between.
    """
    if previous and since and since > previous:
        return previous
    return max(previous or "", min(until, now))


def days_ahead_of_washington(now=None):
    """1 while the computer's date is a day ahead of the date in Washington DC, else 0.

    Uses UTC-5 all year, which is at most an hour late in summer.
    """
    now = now or local_now()
    return max(0, (now.date() - now.astimezone(timezone(timedelta(hours=-5))).date()).days)


def window_start(state, name, run_date, since=None):
    """First posting date to fetch (YYYY-MM-DD) for sources that give only a date."""
    if since:
        return since
    rd = _day(run_date)
    floor = rd - timedelta(days=MAX_LOOKBACK_DAYS)
    last = (state.get("covered") or {}).get(name)
    # One day of overlap guards against time-zone edges; seen keys remove the repeats.
    start = _day(last[:10]) - timedelta(days=1) if last else rd - timedelta(days=FIRST_RUN_LOOKBACK_DAYS)
    return max(start, floor).isoformat()


def sam_days(state, run_date, since=None, until=None):
    """(first_day, last_day) of whole days to fetch from SAM.gov; last_day is yesterday or earlier,
    in Washington: the day must be over there, or its later notices would be missed."""
    rd = _day(run_date)
    last = rd - timedelta(days=1 + days_ahead_of_washington())
    if until:
        last = min(last, _day(until) - timedelta(days=1))
    if since:
        first = _day(since)
    else:
        floor = rd - timedelta(days=MAX_LOOKBACK_DAYS)
        done = state.get("samgov_last_day")
        first = _day(done) + timedelta(days=1) if done else rd - timedelta(days=FIRST_RUN_LOOKBACK_DAYS)
        first = max(first, floor)
    return first.isoformat(), last.isoformat()


def sam_progress(state, run_date, status, since=None, until=None):
    """The last SAM.gov day fetched without a gap, to save when this run is published (or None)."""
    before = state.get("samgov_last_day")
    first = _day(sam_days(state, run_date, since, until)[0])
    if since and before and first > _day(before) + timedelta(days=1):
        return before                     # a back-fill further on: the days in between are still due
    # Nothing fetched on the very first run: remember where it should start next time.
    return status.get("last_day_covered") or before or (first - timedelta(days=1)).isoformat()


def sam_key_warning(today):
    raw = env("SAM_API_KEY_CREATED", "")
    try:
        age = (today - _day(raw)).days
    except ValueError:
        return "SAM_API_KEY_CREATED is not set in .env, so the key's age cannot be checked"
    if age >= SAM_KEY_WARN_DAYS:
        return (f"The SAM.gov API key is {age} days old; keys may expire after about 90 days. Create a new key under "
                f"SAM.gov > Account Details and update SAM_API_KEY and SAM_API_KEY_CREATED in .env.")
    return None


def _fetch_sam(state, run_date, since, until, max_calls, status):
    from sources import samgov
    first, last = sam_days(state, run_date, since, until)
    if first > last:
        status["note"] = "up to date"
        return []
    items, info = samgov.fetch(first, last, max_calls=max_calls)
    status.update(info)
    if info["days_missed"]:
        why = ("SAM.gov's daily request limit for this key was reached" if info.get("rate_limited")
               else "this run's request cap (SAM_MAX_CALLS) was reached")
        left = "of this back-fill not fetched" if since else "left for the next run"
        status["note"] = (f"{why}; {len(info['days_missed'])} day(s) {left}. "
                          f"Raise SAM_MAX_CALLS if your SAM.gov account allows more requests.")
        if not info["days_covered"]:
            status["status"] = "limited: no days fetched"
    return items


def fetch_by_day(name, state, run_date, since=None, until=None, sam_max_calls=None, status=None):
    """Fetch one source for the whole days still due according to `state`.

    `until` (exclusive) is for back-fills. `status` collects notes, and for SAM.gov the days covered.
    """
    from sources import grantsgov, reliefweb, undp, worldbank
    status = {} if status is None else status
    if name == "samgov":
        return _fetch_sam(state, run_date, since, until, sam_max_calls, status)
    start = window_start(state, name, run_date, since)
    if name == "reliefweb":
        return reliefweb.fetch(f"{start}T00:00:00+00:00", f"{until}T00:00:00+00:00" if until else None)
    if name == "grantsgov":
        items = grantsgov.fetch(_day(start), status=status)
    elif name == "worldbank":
        items = worldbank.fetch(start, status=status)
    elif name == "undp":
        items = undp.fetch(start)
    else:
        raise ValueError(f"unknown source {name}")
    return [c for c in items if not until or not c["posted"] or c["posted"] < until]
