"""
SAM.gov Contract Opportunities (US federal contract notices), filtered by [samgov] in settings.toml.

API: https://api.sam.gov/opportunities/v2/search (docs: open.gsa.gov/api/get-opportunities-public-api).
Needs SAM_API_KEY in .env (a personal public API key from SAM.gov Account Details). A key with
no SAM.gov role allows 10 requests a day; with a role, 1,000. SAM_MAX_CALLS caps the requests
one run may make (default 8, for the 10-a-day key); raise it if your account allows more.
`offset` is a page index (tested in December 2026). There is no country filter, so a day's notices
(about 1,400 on a weekday) are pulled and filtered here; descriptions cost one request each and
are fetched only for listings that pass the filter, those performed in a focus country first.

The API key travels in the query string, so errors are re-raised without the URL, and the key is
sent only to api.sam.gov.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from common import clip, env, html_to_text, tidy
import geo
from settings import CFG

API_HOST = "https://api.sam.gov/"
SEARCH_URL = f"{API_HOST}opportunities/v2/search"
PUBLIC_URL = "https://sam.gov/opp/{id}/view"
SOURCE_TYPE = "SAM.gov"
PAGE_SIZE = 1000
TEXT_LIMIT = 12000

# Departments (start of the notice's agency path) and offices (anywhere in it) whose notices are kept.
DEPARTMENTS = tuple(d.upper() for d in CFG["samgov"]["departments"])
OFFICES = tuple(o.upper() for o in CFG["samgov"]["offices"])
DROP_TYPES = {"Award Notice", "Justification", "Sale of Surplus Property",
              "Intent to Bundle Requirements (DoD-Funded)"}
# First letter of the service codes (PSC) kept. Codes for goods start with a digit.
SERVICE_PSC = set(CFG["samgov"]["service_codes"].upper())
# Country names for notices that give only a code, or an unusual name.
COUNTRY_NAMES = {k.upper(): v for k, v in CFG["geography"]["country_names"].items()}
IN_FOCUS = f"Place of performance in {geo.LABEL}"


class BudgetExhausted(Exception):
    """This run's request cap (SAM_MAX_CALLS) is used up."""


class RateLimited(BudgetExhausted):
    """SAM.gov refused with 429: the key's daily allowance is used up. Treated like the cap."""


class _SameHost(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only within api.sam.gov, because the address carries the key."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(API_HOST):
            return None                   # urllib then reports the redirect as an HTTP error
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Client:
    def __init__(self, key, max_calls, opener=None):
        self.key, self.max_calls, self.calls, self.rate_limited = key, max_calls, 0, False
        self.opener = opener or self._open

    @staticmethod
    def _open(url):
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.build_opener(_SameHost).open(req, timeout=90) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def get(self, url, params, retries=0):
        """One request. `retries` repeats it after a server or connection error; each try counts."""
        for attempt in range(retries + 1):
            try:
                return self._request(url, params)
            except ConnectionError:
                if attempt == retries:
                    raise
                time.sleep(5 * (attempt + 1))

    def _request(self, url, params):
        if not url.startswith(API_HOST):
            raise RuntimeError("SAM.gov gave a link outside api.sam.gov; not followed")
        if self.calls >= self.max_calls:
            raise BudgetExhausted()
        self.calls += 1
        full = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode({**params, 'api_key': self.key})}"
        try:
            return self.opener(full)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                self.rate_limited = True
                raise RateLimited() from None
            if exc.code >= 500:
                raise ConnectionError(f"SAM.gov HTTP {exc.code} from {url.split('?')[0]}") from None
            hint = " (API key missing, wrong or expired?)" if exc.code in (401, 403) else ""
            raise RuntimeError(f"SAM.gov HTTP {exc.code}{hint} from {url.split('?')[0]}") from None
        except Exception as exc:  # noqa: BLE001 - the original message may contain the key
            raise ConnectionError(f"Could not reach SAM.gov ({type(exc).__name__})") from None


def _dept(o):
    return (o.get("fullParentPathName") or "").upper()


def _pop_country(o):
    c = ((o.get("placeOfPerformance") or {}).get("country") or {})
    return (c.get("code") or "").upper() or None, (c.get("name") or "").strip() or None


def relevance(o):
    """Return why a notice is kept, or None to drop it (local filter, before any scoring)."""
    if o.get("type") in DROP_TYPES or o.get("baseType") in DROP_TYPES:
        return None
    psc = (o.get("classificationCode") or "").strip().upper()
    if psc and psc[0] not in SERVICE_PSC:
        return None
    code, _ = _pop_country(o)
    dept = _dept(o)
    if code and code in geo.FOCUS_ISO3:
        return IN_FOCUS
    if geo.ENABLED and code and code != "USA":
        return None                       # performed outside both the US and the focus area
    if dept.startswith(DEPARTMENTS) or any(x in dept for x in OFFICES):
        return "Agency on the settings list"
    if geo.names_focus(o.get("title") or ""):
        return f"Title names a country in {geo.LABEL}"
    return None


def _days(first, last):
    out, d = [], first
    while d <= last:
        out.append(d)
        d += timedelta(days=1)
    return out                            # oldest first


def fetch(first_day, last_day, max_calls=None, opener=None):
    """Return (candidates, info) for notices posted on whole days first_day..last_day (YYYY-MM-DD).

    Days are fetched oldest first. If the request budget runs out, the remaining days are
    reported in info["days_missed"] so the next run starts from them; info["last_day_covered"]
    is the last day fetched completely (None if none).
    """
    key = env("SAM_API_KEY", required=True)
    max_calls = int(max_calls or env("SAM_MAX_CALLS", "8"))
    client = _Client(key, max_calls, opener)
    days = _days(date.fromisoformat(first_day), date.fromisoformat(last_day))

    raw, covered, missed = [], [], []
    try:
        for d in days:
            stamp = d.strftime("%m/%d/%Y")
            page = 0
            while True:
                resp = json.loads(client.get(SEARCH_URL, {
                    "postedFrom": stamp, "postedTo": stamp, "limit": PAGE_SIZE, "offset": page}, retries=2))
                batch = resp.get("opportunitiesData") or []
                # An incomplete reply is an error, never "nothing new".
                if "totalRecords" not in resp or (not batch and page * PAGE_SIZE < int(resp["totalRecords"] or 0)):
                    raise RuntimeError("SAM.gov returned an incomplete reply; its interface may have changed")
                raw += batch
                page += 1
                if not batch or page * PAGE_SIZE >= int(resp.get("totalRecords") or 0):
                    break
            covered.append(d.isoformat())
    except BudgetExhausted:
        missed = [d.isoformat() for d in days if d.isoformat() not in covered]

    kept, seen = [], set()
    for o in raw:
        nid = o.get("noticeId")
        why = relevance(o)
        if nid and why and nid not in seen:
            seen.add(nid)
            kept.append((o, why))
    # Most promising first, so the description budget goes where it matters.
    kept.sort(key=lambda p: p[1] != IN_FOCUS)

    out, described = [], 0
    for o, why in kept:
        rec = normalise(o, why)
        if (o.get("description") or "").startswith("http"):
            try:
                body = client.get(o["description"], {})
                try:
                    body = json.loads(body).get("description") or ""
                except (ValueError, AttributeError):
                    pass
                text = html_to_text(body)
                if text:
                    rec["text"], rec["text_truncated"] = clip(f"{rec['text']}\n\n{text}", TEXT_LIMIT)
                    rec["title_only"] = False
                    described += 1
            except BudgetExhausted:
                pass                       # keep the title-only record
            except (RuntimeError, ConnectionError) as exc:
                print(f"  SAM.gov description not fetched ({exc}); scoring on the title")
        out.append(rec)

    info = {"calls": client.calls, "fetched": len(raw), "kept": len(out), "days_covered": covered,
            "days_missed": missed, "last_day_covered": covered[-1] if covered else None,
            "descriptions": described, "partial": bool(missed), "rate_limited": client.rate_limited}
    return out, info


def normalise(o, why=None):
    code, name = _pop_country(o)
    country = COUNTRY_NAMES.get(code) or (name.title() if name else None)
    parts = [p.strip().title() for p in (o.get("fullParentPathName") or "").split(".") if p.strip()]
    org = " / ".join(dict.fromkeys(parts)) or None   # drop repeated levels
    set_aside = o.get("typeOfSetAsideDescription") or o.get("typeOfSetAside")
    facts = [
        f"Notice type: {o.get('type')}" if o.get("type") else "",
        f"Set-aside: {set_aside} (for-profit small businesses only)" if set_aside else "",
        f"NAICS: {o.get('naicsCode')}" if o.get("naicsCode") else "",
        f"Product/service code: {o.get('classificationCode')}" if o.get("classificationCode") else "",
        f"Solicitation number: {o.get('solicitationNumber')}" if o.get("solicitationNumber") else "",
        f"Kept because: {why}" if why else "",
    ]
    return {
        "key": f"SAM-{o['noticeId']}",
        "source_type": SOURCE_TYPE,
        "source_id": o["noticeId"],
        "title": tidy(o.get("title") or "Untitled"),
        "url": PUBLIC_URL.format(id=o["noticeId"]),
        "issuing_org": org,
        "countries": [country] if country else [],
        "country_iso3": [code] if country else None,
        "posted": (o.get("postedDate") or "")[:10] or None,
        "deadline": (o.get("responseDeadLine") or "")[:10] or None,
        "deadline_estimated": False,
        "max_funding": None,
        "estimated_total_funding": None,
        "agency_code": None,
        "opp_status": "posted",
        "eligibility": "; ".join(x for x in facts if x) or None,
        "themes": [],
        "text": tidy(o.get("title") or ""),
        "text_truncated": False,
        "title_only": True,
        "set_aside": bool(set_aside),
    }
