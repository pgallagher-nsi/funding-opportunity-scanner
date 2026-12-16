"""
ReliefWeb v2 jobs API: Consultancy and Tender/RFPs/EOIs postings ([reliefweb] job_types).

Docs: https://apidoc.reliefweb.int/  (an approved appname is required)
"""

from common import clip, env, http_json, iso_date, tidy
from settings import CFG

API_URL = "https://api.reliefweb.int/v2/jobs"

# ReliefWeb job type IDs (taken from the reliefweb.int jobs filter; checked on each run
# against the type.name returned by the API, see fetch()).
TYPES = {
    264: "ReliefWeb consultancy",
    52695: "ReliefWeb tender",
}
EXPECTED_TYPE_NAMES = {264: "Consultancy", 52695: "Tender/RFPs/EOIs"}
WANTED_TYPES = [i for i, name in TYPES.items() if name.split()[1] in CFG["reliefweb"]["job_types"]]

FIELDS = [
    "title", "url", "url_alias",
    "source.name", "source.shortname",
    "country.name", "country.iso3",
    "date.created", "date.closing",
    "type.id", "type.name",
    "theme.name", "career_categories.name",
    "body", "how_to_apply",
]

PAGE_SIZE = 500
TEXT_LIMIT = 12000  # characters of posting text passed to scoring


def fetch(since_iso, until_iso=None):
    """Return normalised candidates created in [since, until)."""
    appname = env("RELIEFWEB_APPNAME", required=True)
    date_filter = {"from": since_iso}
    if until_iso:
        date_filter["to"] = until_iso

    items, offset = [], 0
    while True:
        payload = {
            "offset": offset,
            "limit": PAGE_SIZE,
            "fields": {"include": FIELDS},
            "filter": {
                "operator": "AND",
                "conditions": [
                    {"field": "type.id", "value": WANTED_TYPES, "operator": "OR"},
                    {"field": "date.created", "value": date_filter},
                ],
            },
            "sort": ["date.created:asc"],
        }
        resp = http_json(f"{API_URL}?appname={appname}", payload)
        batch = resp.get("data", [])
        items.extend(batch)
        offset += len(batch)
        if not batch or offset >= resp.get("totalCount", 0):
            break

    return [normalise(item) for item in items]


def normalise(item):
    f = item.get("fields", {})
    types = f.get("type") or []
    type_id = types[0].get("id") if types else None
    type_name = types[0].get("name") if types else None
    if type_id in EXPECTED_TYPE_NAMES and type_name != EXPECTED_TYPE_NAMES[type_id]:
        # A changed taxonomy would silently mislabel items; fail loudly instead.
        raise RuntimeError(f"ReliefWeb type {type_id} is now named '{type_name}'; update TYPES.")

    sources = f.get("source") or []
    if isinstance(sources, dict):
        sources = [sources]
    country_rows = [c for c in (f.get("country") or []) if c.get("name")]
    countries = [c["name"] for c in country_rows]
    country_iso3 = [(c.get("iso3") or "").upper() or None for c in country_rows]

    body = tidy(f.get("body", ""))
    how = tidy(f.get("how_to_apply", ""))
    text = body + (f"\n\nHow to apply:\n{how}" if how else "")
    text, truncated = clip(text, TEXT_LIMIT)

    dates = f.get("date") or {}
    return {
        "key": f"RW-{item['id']}",
        "source_type": TYPES.get(type_id, f"ReliefWeb type {type_id}"),
        "source_id": str(item["id"]),
        "title": tidy(f.get("title", "Untitled")),
        "url": f.get("url_alias") or f.get("url") or f"https://reliefweb.int/node/{item['id']}",
        "issuing_org": ", ".join(s.get("name", "") for s in sources if s.get("name")) or None,
        "countries": countries,
        "country_iso3": country_iso3,   # used by the geography filter (geo.py)
        "posted": iso_date(dates.get("created")),
        "deadline": iso_date(dates.get("closing")),
        "deadline_estimated": False,
        "max_funding": None,          # ReliefWeb has no structured amount; scoring extracts only if stated
        "estimated_total_funding": None,
        "agency_code": None,
        "opp_status": "posted",
        "eligibility": None,
        "themes": [t.get("name") for t in (f.get("theme") or []) if t.get("name")],
        "text": text,
        "text_truncated": truncated,
    }
