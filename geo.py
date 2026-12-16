"""
Geography filter: leave out listings that are clearly outside your focus countries.

The focus countries, their label and the exceptions are set in settings.toml ([geography]).
With filter = false nothing is left out here and every listing is scored.

With the filter on, a listing is dropped only when it is CLEARLY outside the focus area:

ReliefWeb, World Bank, UNDP, SAM.gov
             dropped when the source's country field lists only countries outside the focus
             area. Kept when it lists at least one focus country, a name in always_keep, or no
             country at all (remote, global or unspecified work). For the last three sources,
             region names that contain a word in region_words are kept too.
Grants.gov   State Department listings issued by a single embassy or mission ("U.S. Mission to
             <country>") outside the focus area are dropped. Bureaus, offices and every other
             agency are kept, because they can fund work anywhere.

Safety valves, in the "keep" direction:
- Any listing that triggers a top-tier rule or rule hint is kept, whatever its geography.
- A listing that would be dropped is kept if its title (or, for Grants.gov, its text) names a
  focus country, so a misspelt country or a new embassy code cannot drop a relevant listing.

Dropped listings are written to excluded.json in the run folder with the reason, and the email
shows how many were left out.

Second check, after scoring. Many listings have no country tag, so the filter above keeps them.
Claude reads the full text when it scores and extracts the countries where the work happens. If
those are all outside the focus area (and no rule or rule hint fired), validate leaves the
listing out and counts it (post_score_reason). This is done after scoring rather than by a
keyword scan of the text, because Claude can tell "work in Peru" from "head office in Geneva"
or "experience in Peru preferred"; a keyword scan cannot.
"""

import re

import rules
from settings import CFG

_G = CFG["geography"]
ENABLED = _G["filter"]
LABEL = _G["label"]
FOCUS_ISO3 = {c.upper() for c in _G["iso3"]}
EXTRA_EMBASSY_CODES = {c.upper() for c in _G["extra_embassy_codes"]}
ALWAYS_KEEP = {n.strip().lower() for n in _G["always_keep"]}
_FOCUS_NAME_SET = {n.lower() for n in _G["countries"]}


def _alternatives(names):
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


# Whole names only: "Dominica" must not match "Dominican Republic".
_FOCUS_RE = re.compile(rf"(?<![\w-])({_alternatives(_G['countries'])})(?![\w-])", re.I) if _G["countries"] else None
# Phrases that contain a focus name or region word but mean somewhere else ("New Mexico" for Mexico).
_IGNORE_RE = re.compile(rf"(?<!\w)({_alternatives(_G['ignore_phrases'])})", re.I) if _G["ignore_phrases"] else None
_REGIONS = rf"|(?<!\w)({_alternatives(_G['region_words'])})" if _G["region_words"] else ""
_REGION_KEEP_RE = re.compile(r"\b(world|global)\b" + _REGIONS, re.I)
# Extracted "countries" that mean the work is not tied to one place outside the focus area: keep.
_POST_KEEP_RE = re.compile(
    r"\b(global|worldwide|world|remote|home[- ]based|multiple|various|several|international|"
    r"not specified|unspecified)\b"
    + (rf"|(?<!\w)({_alternatives(_G['always_keep'])})(?!\w)" if _G["always_keep"] else "") + _REGIONS, re.I)

# Sources whose listings carry a country or region name (World Bank project country, UNDP duty
# station, SAM.gov place of performance).
COUNTRY_FIELD_SOURCES = {"World Bank", "UNDP", "SAM.gov"}

EMBASSY_ISSUER_RE = re.compile(r"^\s*(u\.?s\.? (mission|embassy|consulate)\b|american institute in taiwan)", re.I)

# "U.S. Mission to Ecuador", "U.S. Embassy in Ecuador", "U.S. Embassy Quito, Ecuador" -> host country text.
_HOST_RE = re.compile(r"^\s*u\.?s\.? (?:mission|embassy|consulate(?: general)?)\s*(?:to|in)?\s+(.+?)\s*$", re.I)
# Issuer spellings on Grants.gov that differ from the usual name.
_HOST_FIXES = {"cote d ivoire": "Côte d'Ivoire", "cote d'ivoire": "Côte d'Ivoire", "curacao": "Curaçao"}
# Missions to international bodies have no host country (most also fail the 3-letter code test).
_INTL_BODY_RE = re.compile(r"\b(union|organi[sz]ations?|nations|asean|osce|nato|oas)\b", re.I)


def issuer_country(issuer, agency_code):
    """Host country of a single U.S. embassy or mission issuing a Grants.gov listing, or None.

    Only embassy-style issuers with a three-letter DOS code count (the same test as the
    geography filter). A leading "the" is dropped ("the Philippines"). Bureaus, offices and
    missions to international bodies ("U.S. Mission to the European Union", DOS-UNVIE) return
    None, since they have no single host country.
    """
    code = (agency_code or "").upper()
    suffix = code[4:] if code.startswith("DOS-") else ""
    if not (len(suffix) == 3 and suffix.isalpha() and EMBASSY_ISSUER_RE.match(issuer or "")):
        return None
    if re.match(r"^\s*american institute in taiwan", issuer, re.I):
        return "Taiwan"
    m = _HOST_RE.match(issuer)
    if not m:
        return None
    host = m.group(1).split(",")[-1].strip()      # "Quito, Ecuador" -> "Ecuador"
    host = re.sub(r"^the\s+", "", host, flags=re.I)  # "the Philippines" -> "Philippines"
    if not host or _INTL_BODY_RE.search(host):
        return None
    return _HOST_FIXES.get(host.lower(), host)


def _clean(text):
    return _IGNORE_RE.sub(" ", text or "") if _IGNORE_RE else (text or "")


def names_focus(text):
    """True if the text names a focus country."""
    return bool(_FOCUS_RE and _FOCUS_RE.search(_clean(text)))


def _is_focus_country(name, iso3=None):
    if iso3 and iso3.upper() in FOCUS_ISO3:
        return True
    return (name or "").strip().lower() in _FOCUS_NAME_SET or names_focus(name)


def exclusion_reason(c):
    """Return why a listing is outside scope, or None to keep it (and score it)."""
    if not ENABLED or rules.deterministic_rules(c) or rules.hints(c):
        return None
    source = c.get("source_type") or ""

    if source.startswith("ReliefWeb") or source in COUNTRY_FIELD_SOURCES:
        countries = c.get("countries") or []
        if not countries:
            return None
        iso3 = c.get("country_iso3") or [None] * len(countries)
        if any(_is_focus_country(n, i) for n, i in zip(countries, iso3)):
            return None
        if source in COUNTRY_FIELD_SOURCES and any(_REGION_KEEP_RE.search(_clean(n)) for n in countries):
            return None
        if any(n.strip().lower() in ALWAYS_KEEP for n in countries):
            return None
        if names_focus(c.get("title", "")):
            return None
        return f"Countries outside {LABEL}: {', '.join(countries)}"

    if source == "Grants.gov":
        code = (c.get("agency_code") or "").upper()
        if not code.startswith("DOS"):
            return None                         # other agencies are kept
        suffix = code[4:]
        issuer = c.get("issuing_org") or ""
        is_embassy = bool(EMBASSY_ISSUER_RE.match(issuer)) and len(suffix) == 3 and suffix.isalpha()
        if not is_embassy:
            return None                         # bureaus and offices are global
        if suffix in FOCUS_ISO3 or suffix in EXTRA_EMBASSY_CODES or names_focus(issuer):
            return None
        if names_focus(f"{c.get('title', '')}\n{c.get('text', '')}"):
            return None
        return f"Issued by a single embassy outside {LABEL}: {issuer.strip()}"

    return None


def post_score_reason(c, countries, rules_fired=()):
    """After scoring: why an untagged listing is out of scope, or None to keep it.

    `countries` are the ones Claude extracted from the full listing text. Only listings with no
    country tag are considered; tagged ones were already decided by the filter before scoring,
    and Grants.gov listings are left to the issuer test above.
    """
    source = c.get("source_type") or ""
    if not ENABLED or not (source.startswith("ReliefWeb") or source in COUNTRY_FIELD_SOURCES) or c.get("countries"):
        return None
    if rules_fired or rules.deterministic_rules(c) or rules.hints(c):
        return None
    names = [n.strip() for n in countries or [] if n and n.strip()]
    if not names:
        return None                                  # Claude found no country: keep
    if any(_is_focus_country(n) or _POST_KEEP_RE.search(_clean(n)) for n in names):
        return None
    if names_focus(c.get("title", "")):
        return None
    return f"Work located outside {LABEL} (read from the listing text): {', '.join(names)}"


def split(candidates):
    """Return (kept, excluded); excluded items carry an 'exclusion_reason'."""
    kept, excluded = [], []
    for c in candidates:
        reason = exclusion_reason(c)
        if reason:
            excluded.append({**c, "exclusion_reason": reason})
        else:
            kept.append(c)
    return kept, excluded
