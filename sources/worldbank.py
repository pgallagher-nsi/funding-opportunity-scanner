"""
World Bank procurement notices: Requests for Expression of Interest for consulting services.

API: https://search.worldbank.org/api/v2/procnotices (public, no key). Licence: CC BY 4.0
(World Bank Data Catalog, dataset 0037776). Parameters are not formally documented; the ones
used here were tested in December 2026. The API has no working date filter, so results are
sorted newest first and paging stops at the start of the window.
"""

import urllib.parse
from datetime import datetime

from common import clip, html_to_text, http_json, tidy
from settings import USER_AGENT

API_URL = "https://search.worldbank.org/api/v2/procnotices"
DETAIL_URL = "https://projects.worldbank.org/en/projects-operations/procurement-detail/{id}"
SOURCE_TYPE = "World Bank"
PAGE_SIZE = 200
MAX_PAGES = 10          # 2,000 notices; about two weeks of consulting REOIs worldwide
TEXT_LIMIT = 12000
FIELDS = ("id,notice_type,noticedate,notice_lang_name,project_ctry_name,project_id,project_name,"
          "bid_reference_no,bid_description,procurement_method_name,submission_deadline_date,"
          "submission_deadline_time,contact_organization,notice_text")


def _page(offset):
    query = {
        "format": "json", "rows": PAGE_SIZE, "os": offset, "srt": "noticedate", "order": "desc",
        "procurement_group": "CS", "notice_type": "Request for Expression of Interest", "fl": FIELDS,
    }
    return http_json(f"{API_URL}?{urllib.parse.urlencode(query)}",
                     headers={"User-Agent": USER_AGENT})


def notice_date(value):
    """'15-Dec-2026' -> '2026-12-15', or None."""
    try:
        return datetime.strptime(value or "", "%d-%b-%Y").date().isoformat()
    except ValueError:
        return None


def fetch(since_date, page_fn=_page, status=None):
    """Return normalised REOIs with a notice date on or after since_date (YYYY-MM-DD).

    A reply without notices is an error, never "nothing new": the search has no date filter, so
    older notices should always come back.
    """
    out, offset = [], 0
    for _ in range(MAX_PAGES):
        resp = page_fn(offset)
        batch = resp.get("procnotices") or []
        total = int(resp.get("total") or 0)
        if not batch:
            if offset == 0 or offset < total:
                raise RuntimeError("World Bank returned no notices; its interface may have changed")
            break
        stop = False
        for n in batch:
            posted = notice_date(n.get("noticedate"))
            if posted and posted < since_date:
                stop = True          # sorted newest first: everything after this is older
                break
            if n.get("notice_type") == "Request for Expression of Interest":
                out.append(normalise(n))
        offset += len(batch)
        if stop or offset >= total:
            break
    else:
        if status is not None:
            status["note"] = f"page limit reached before {since_date}; older notices were not fetched"
    return out


def normalise(n):
    text = html_to_text(n.get("notice_text") or "")
    if not text:
        text = tidy(n.get("bid_description") or "")
    text, truncated = clip(text, TEXT_LIMIT)
    method = n.get("procurement_method_name") or ""
    deadline = (n.get("submission_deadline_date") or "")[:10] or None
    country = (n.get("project_ctry_name") or "").strip()
    project = n.get("project_name") or ""
    return {
        "key": f"WB-{n['id']}",
        "source_type": SOURCE_TYPE,
        "source_id": n["id"],
        "title": tidy(n.get("bid_description") or project or "Untitled"),
        "url": DETAIL_URL.format(id=n["id"]),
        "issuing_org": tidy(n.get("contact_organization") or "") or None,
        "countries": [country] if country else [],
        "posted": notice_date(n.get("noticedate")),
        "deadline": deadline,
        "deadline_estimated": False,
        "max_funding": None,
        "estimated_total_funding": None,
        "agency_code": None,
        "opp_status": "posted",
        # Structured facts the scorer should see; "Individual Consultant Selection" means individuals only.
        "eligibility": "; ".join(x for x in (
            f"Procurement method: {method}" if method else "",
            f"Project: {project} ({n.get('project_id')})" if project else "",
            f"Reference: {n.get('bid_reference_no')}" if n.get("bid_reference_no") else "",
            f"Language: {n.get('notice_lang_name')}" if n.get("notice_lang_name") else "",
        ) if x) or None,
        "themes": [],
        "text": text,
        "text_truncated": truncated,
    }
