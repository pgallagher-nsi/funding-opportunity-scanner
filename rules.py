"""
Top-tier rules: listings your organisation always wants in the highest tier.

The rules are defined in settings.toml ([[rules]]). Code applies what it can detect reliably
from structured data (agency code, country field) or exact wording. Anything that needs
judgement is applied by Claude during scoring, from the rule's fires_when description, and the
validator forces the tier to Strong whenever any rule fires from either side.
"""

import re
from fnmatch import fnmatchcase

from settings import CFG

RULES = CFG["rules"]
ALL_RULES = [r["name"] for r in RULES]


def _compiled(field):
    return {r["name"]: [re.compile(p, re.I) for p in r[field]] for r in RULES}


_WORDING, _HINTS = _compiled("wording"), _compiled("hint_wording")


def _found(patterns, text):
    return any(p.search(text) for p in patterns)


def _text(c):
    return f"{c.get('title', '')}\n{c.get('text', '')}"


def deterministic_rules(c):
    """Return the list of rules that structured data or exact wording proves."""
    text, agency = _text(c), (c.get("agency_code") or "").upper()
    countries = {name.lower() for name in c.get("countries") or []}
    hits = []
    for r in RULES:
        if (agency and any(fnmatchcase(agency, a.upper()) for a in r["agency_codes"])) \
                or countries & {x.lower() for x in r["countries"]} \
                or _found(_WORDING[r["name"]], text):
            hits.append(r["name"])
    return hits


def hints(c):
    """Rules whose hint wording appears: the validator warns if the rule then does not fire.

    Hints never change the tier by themselves, but a listing with one is never dropped by the
    geography filter.
    """
    text = _text(c)
    return [r["name"] for r in RULES if _found(_HINTS[r["name"]], text)]


def for_scoring():
    """Rule names and descriptions, copied into candidates.json for Claude to apply."""
    return [{"name": r["name"], "fires_when": r["fires_when"]} for r in RULES]


def agency_code_only(c):
    """True if the only rules on a listing are ones the code proves from the agency code alone."""
    plain = {r["name"] for r in RULES if r["agency_codes"] and not (r["countries"] or r["wording"]
                                                                   or r["hint_wording"])}
    fired = set(c.get("rules_code") or [])
    return bool(fired) and fired <= plain and not c.get("hints")
