"""
UNDP procurement notices, from UNDP's official RSS feeds.

Feed: https://procurement-notices.undp.org/rss_feeds/<code>.xml, updated hourly. The code is
[undp] feed in settings.toml: rss for every notice, or a regional or country feed from the list
at procurement-notices.undp.org/proc_notices_rss_feed.cfm.
Each item gives a title, link, posted date, country and deadline but no description, so the
notice page is fetched for its text. If that fails the listing is scored on its title and
marked title_only. Check UNDP's terms of use before you share its notices with others (see README).
"""

import re
import urllib.parse
import xml.etree.ElementTree as ET

from common import clip, html_to_text, http_text, iso_date, tidy
from settings import CFG, USER_AGENT

FEED_URL = f"https://procurement-notices.undp.org/rss_feeds/{CFG['undp']['feed']}.xml"
SOURCE_TYPE = "UNDP"
TEXT_LIMIT = 12000
MIN_PAGE_TEXT = 200   # shorter page text is treated as a failed fetch


def _get(url):
    # The feed declares ISO-8859-1 but uses Windows-1252 (byte 0x96 is an en dash).
    return http_text(url, headers={"User-Agent": USER_AGENT}, encoding="cp1252" if url == FEED_URL else None)


def _local(tag):
    return tag.split("}")[-1]


def parse_feed(xml_text):
    """Return a list of {field: text} dicts, one per <item>, namespaces stripped."""
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        fields = {}
        for child in item:
            name = _local(child.tag)
            fields.setdefault(name, (child.text or "").strip())   # first wins (title appears twice)
        items.append(fields)
    return items


def notice_id(link):
    """'...view_notice.cfm?notice_id=20002' -> 'N20002'; nego_id=10001 -> 'G10001'."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(link or "").query)
    if q.get("notice_id"):
        return f"N{q['notice_id'][0]}"
    if q.get("nego_id"):
        return f"G{q['nego_id'][0]}"
    return None


_SCRIPT_RE = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.I | re.S)


def notice_html(page):
    """The notice itself: the <main> section from the metadata block on, without scripts or menus."""
    page = _SCRIPT_RE.sub(" ", page)
    start = page.find('class="postMetadata"')
    if start < 0:
        start = page.find("<main")
    end = page.find("</main>", max(start, 0))
    if start < 0:
        return page
    return page[page.rfind("<", 0, start):end if end > 0 else None]


def page_text(url, get=_get):
    """Readable text of a notice page, or '' if it cannot be fetched or is too short."""
    try:
        text = html_to_text(notice_html(get(url)))
    except Exception as exc:  # noqa: BLE001 - a failed page only costs the description
        print(f"  UNDP page not fetched ({exc}); scoring on the title")
        return ""
    return text if len(text) >= MIN_PAGE_TEXT else ""


def fetch(since_date, get=_get, fetch_pages=True):
    """Return normalised notices posted on or after since_date (YYYY-MM-DD)."""
    out = []
    for item in parse_feed(get(FEED_URL)):
        posted = iso_date(item.get("date"))
        if not posted or posted < since_date:
            continue
        rec = normalise(item)
        if rec is None:
            continue
        if fetch_pages:
            text = page_text(rec["url"], get=get)
            if text:
                rec["text"], rec["text_truncated"] = clip(text, TEXT_LIMIT)
                rec["title_only"] = False
        out.append(rec)
    return out


def normalise(item):
    nid = notice_id(item.get("link"))
    if not nid:
        return None
    country = tidy(item.get("duty_station_cty") or "").title() or None
    title = tidy(item.get("subject") or item.get("title") or "Untitled")
    title = re.sub(r"\s+-\s+UNDP$", "", title)
    return {
        "key": f"UNDP-{nid}",
        "source_type": SOURCE_TYPE,
        "source_id": nid,
        "title": title,
        "url": item.get("link"),
        "issuing_org": "UNDP",
        "countries": [country] if country else [],
        "posted": iso_date(item.get("date")),
        "deadline": iso_date(item.get("deadline")),
        "deadline_estimated": False,
        "max_funding": None,
        "estimated_total_funding": None,
        "agency_code": None,
        "opp_status": "posted",
        "eligibility": f"Category: {item['area_desc']}" if item.get("area_desc") else None,
        "themes": [],
        # Until the notice page is read, the scorer has the title and these fields only.
        "text": tidy(" ".join(x for x in (item.get("title"), item.get("description")) if x)),
        "text_truncated": False,
        "title_only": True,
    }
