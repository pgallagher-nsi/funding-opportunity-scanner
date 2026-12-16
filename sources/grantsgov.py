"""
Grants.gov legacy REST API (no key): listings from the agency codes in settings.toml.

search2:          https://www.grants.gov/api/common/search2 (documentation)
fetchOpportunity: https://www.grants.gov/api/common/fetchopportunity (documentation)

The "agencies" filter does not match sub-codes ("DOS" returns nothing), so we page
through all forecasted/posted listings newest first and filter agency codes here.
"""

import html
from datetime import datetime
from fnmatch import fnmatchcase

from common import clip, html_to_text, http_json
import geo
from settings import CFG

SEARCH_URL = "https://api.grants.gov/v1/api/search2"
FETCH_URL = "https://api.grants.gov/v1/api/fetchOpportunity"
DETAIL_URL = "https://www.grants.gov/search-results-detail/{id}"

PAGE_SIZE = 100
MAX_PAGES = 30       # safety stop: 3,000 listings, far more than a week of postings
TEXT_LIMIT = 12000


def wanted_agency(code):
    """True if the code matches [grantsgov] agency_codes; "DOS-*" matches every DOS sub-code."""
    code = (code or "").upper()
    return bool(code) and any(fnmatchcase(code, w.upper()) for w in CFG["grantsgov"]["agency_codes"])


# Department names by the first part of the agency code ("DOS-ECU" -> "DOS").
_DEPARTMENTS = {k.upper(): v for k, v in CFG["grantsgov"]["departments"].items()}


def funder_name(agency_code, agency_name):
    """Department plus office, e.g. 'U.S. Department of State, U.S. Mission to Ecuador'.

    On Grants.gov the agency is both the donor and the contracting organisation, so the code
    sets both fields from this.
    """
    dept = _DEPARTMENTS.get((agency_code or "").upper().split("-")[0])
    name = (agency_name or "").strip()
    if not dept:
        return name or None
    if not name or "department of" in name.lower():
        return name or dept
    return f"{dept}, {name}"


def _parse_us_date(value):
    """Grants.gov search dates are MM/DD/YYYY."""
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except (TypeError, ValueError):
        return None


def search(since_date, statuses="forecasted|posted", max_pages=MAX_PAGES, status=None):
    """Return search hits from wanted agencies opened on or after since_date (a date).

    A reply without listings is an error, never "nothing new": the search covers every agency and
    has no date filter, so older listings should always come back.
    """
    hits, start, reached = [], 0, False
    for _ in range(max_pages):
        resp = http_json(SEARCH_URL, {
            "rows": PAGE_SIZE,
            "startRecordNum": start,
            "oppStatuses": statuses,
            "sortBy": "openDate|desc",
        })
        if resp.get("errorcode") not in (0, None):
            raise RuntimeError(f"Grants.gov search error: {resp.get('msg')}")
        data = resp.get("data") or {}
        page = data.get("oppHits") or []
        if not page:
            if start == 0 or start < int(data.get("hitCount") or 0):
                raise RuntimeError("Grants.gov returned no listings; its interface may have changed")
            reached = True
            break
        for h in page:
            opened = _parse_us_date(h.get("openDate"))
            if opened and opened >= since_date and wanted_agency(h.get("agencyCode")):
                hits.append(h)
        oldest = _parse_us_date(page[-1].get("openDate"))
        if oldest and oldest < since_date:
            reached = True
            break
        start += PAGE_SIZE
    if not reached:
        # Never stop silently: a missed listing is worse than a slow run.
        note = (f"page limit ({max_pages}) reached before {since_date}; older listings were not fetched. "
                f"Fetch again with a higher --gg-max-pages.")
        if status is None:
            print(f"  WARNING Grants.gov: {note}")
        else:
            status["note"] = note
    return hits


def _date_from_str(value):
    """fetchOpportunity dates look like 2027-08-15-00-00-00."""
    if not value or len(value) < 10:
        return None
    return value[:10]


def _amount(value):
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    # Grants.gov uses 0 or 1 as placeholders when no amount is published.
    return amount if amount > 1 else None


def fetch_detail(opp_id):
    return http_json(FETCH_URL, {"opportunityId": int(opp_id)}).get("data", {})


def normalise(hit, detail):
    synopsis = detail.get("synopsis") or {}
    forecast = detail.get("forecast") or {}
    is_forecast = bool(forecast) and not synopsis
    src = forecast if is_forecast else synopsis

    if is_forecast:
        desc = html_to_text(forecast.get("forecastDesc", ""))
        deadline = _date_from_str(forecast.get("estApplicationResponseDateStr"))
    else:
        desc = html_to_text(synopsis.get("synopsisDesc", ""))
        deadline = _date_from_str(synopsis.get("responseDateStr"))

    eligibility_types = [a.get("description") for a in src.get("applicantTypes", []) if a.get("description")]
    elig_text = html_to_text(src.get("applicantEligibilityDesc", ""))
    eligibility = "; ".join(eligibility_types)
    if elig_text:
        eligibility = f"{eligibility}\nAdditional information: {elig_text}" if eligibility else elig_text

    text, truncated = clip(desc, TEXT_LIMIT)
    agency_name = (detail.get("agencyDetails") or {}).get("agencyName") or hit.get("agencyName")
    opened = _parse_us_date(hit.get("openDate"))

    # Grants.gov has no country field. For a single embassy or mission the issuer names the
    # host country; everything else stays empty and scoring extracts countries from the text.
    host = geo.issuer_country(agency_name, hit.get("agencyCode"))

    return {
        "key": f"GG-{hit.get('number') or hit['id']}",
        "source_type": "Grants.gov",
        "source_id": str(hit["id"]),
        "title": html.unescape(hit.get("title", "Untitled")),  # search titles arrive HTML-escaped
        "url": DETAIL_URL.format(id=hit["id"]),
        "issuing_org": agency_name,
        "countries": [host] if host else [],
        "countries_from": "issuer" if host else None,   # derived, not a field the source supplies
        "posted": opened.isoformat() if opened else None,
        "deadline": deadline,
        "deadline_estimated": is_forecast,
        "max_funding": _amount(src.get("awardCeiling")),
        "estimated_total_funding": _amount(src.get("estimatedFunding")),
        "agency_code": hit.get("agencyCode"),
        "opp_status": hit.get("oppStatus"),
        "opportunity_number": hit.get("number"),
        "eligibility": eligibility or None,
        "themes": [],
        "text": text,
        "text_truncated": truncated,
    }


def fetch(since_date, statuses="forecasted|posted", max_pages=MAX_PAGES, status=None):
    """Return normalised candidates for wanted agencies opened since since_date."""
    return [normalise(h, fetch_detail(h["id"])) for h in search(since_date, statuses, max_pages, status)]
