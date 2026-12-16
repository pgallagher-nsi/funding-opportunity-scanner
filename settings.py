"""
Organisation settings, read from settings.toml (copy settings.example.toml to create it).

Everything specific to your organisation lives there: focus countries, top-tier rules, which
sources run and how, and the filters each source uses. Secrets and SharePoint ids stay in .env.

A missing file, an unknown setting name or a value of the wrong type is reported as an error
rather than ignored: a misspelt setting would otherwise change what the scan finds without
anyone noticing. scan.py refuses to run while ERROR is set, except for the alert command.
"""

import os
import re
import tomllib
from pathlib import Path

from common import ROOT, iso_day

PATH = Path(os.environ.get("SCANNER_SETTINGS") or ROOT / "settings.toml")

SOURCE_NAMES = ["reliefweb", "grantsgov", "worldbank", "undp", "samgov"]
MODES = ("live", "trial", "off")
HOLIDAY_CALENDARS = ("none", "us-federal")
JOB_TYPES = ("consultancy", "tender")

# Also the list of allowed setting names. An empty list or {} here sets the type only.
DEFAULTS = {
    "organisation": {"name": "", "capabilities_path": "capabilities.docx",
                     "user_agent": "FundingOpportunityScanner", "email_intro": ""},
    "schedule": {"holidays": "none", "skip_dates": []},
    "sources": {"reliefweb": "live", "grantsgov": "live", "worldbank": "trial", "undp": "off", "samgov": "off"},
    "geography": {"filter": False, "label": "the focus area", "countries": [], "iso3": [], "region_words": [],
                  "ignore_phrases": [], "always_keep": ["World"], "extra_embassy_codes": [],
                  "country_names": {}},
    "rules": [],
    "reliefweb": {"job_types": ["consultancy", "tender"]},
    "grantsgov": {"agency_codes": [], "departments": {}},
    "undp": {"feed": "rss"},
    "samgov": {"departments": [], "offices": [], "service_codes": "ABFGQRU"},
    "scoring": {"language_flags": [], "extra_donor_names": []},
    "evaluation": {"strong_countries": [], "other_countries": [], "edge_countries": [], "sector_words": []},
}
RULE_FIELDS = {"name": "", "fires_when": "", "agency_codes": [], "countries": [], "wording": [], "hint_wording": []}


class SettingsError(Exception):
    pass


def _typed(value, default, where):
    if type(value) is not type(default):
        raise SettingsError(f"{where} should be {_kind(default)}, not {_kind(value)}")
    return value


def _kind(v):
    return {bool: "true or false", str: "text in quotes", list: "a list in [ ]", dict: "a table"}.get(
        type(v), type(v).__name__)


def _strings(values, where):
    if not all(isinstance(v, str) and v.strip() for v in values):
        raise SettingsError(f"{where} should contain only text in quotes, with no empty entries")
    if not where.endswith(("wording", "region_words", "sector_words")):       # matched inside text
        for v in values:
            if v != v.strip():
                raise SettingsError(f"{where}: {v!r} has a space at the start or end")


def merge(raw):
    """Return the full settings, checking every name and type in `raw`. Raises SettingsError."""
    cfg = {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in DEFAULTS.items()}
    for section, values in raw.items():
        if section not in DEFAULTS:
            raise SettingsError(f"unknown section [{section}]")
        if section == "rules":
            cfg["rules"] = [_rule(r, i) for i, r in enumerate(_typed(values, [], "rules"), 1)]
            continue
        for name, value in _typed(values, {}, f"[{section}]").items():
            where = f"[{section}] {name}"
            if name not in DEFAULTS[section]:
                raise SettingsError(f"unknown setting {where}")
            _typed(value, DEFAULTS[section][name], where)
            if isinstance(value, list) and name not in ("extra_donor_names", "skip_dates"):
                _strings(value, where)
            if isinstance(value, dict):
                _strings(value.values(), where)
            cfg[section][name] = value
    _check(cfg)
    return cfg


def _rule(r, number):
    where = f"rule {number}"
    _typed(r, {}, where)
    for name, value in r.items():
        if name not in RULE_FIELDS:
            raise SettingsError(f"{where}: unknown setting {name}")
        _typed(value, RULE_FIELDS[name], f"{where} {name}")
        if isinstance(value, list):
            _strings(value, f"{where} {name}")
    rule = {k: r.get(k, v) for k, v in RULE_FIELDS.items()}
    if not rule["name"].strip() or not rule["fires_when"].strip():
        raise SettingsError(f"{where} needs both a name and a fires_when description")
    for name in ("wording", "hint_wording"):
        for pattern in rule[name]:
            try:
                compiled = re.compile(pattern, re.I)
            except re.error as exc:
                raise SettingsError(f"{where} {name}: {pattern!r} is not a valid pattern ({exc})") from None
            # Unrelated scraps of text: a pattern that finds something in all of them finds it anywhere.
            if compiled.search("") or all(compiled.search(s) for s in ("zq", "Xylem 7", "kb")):
                raise SettingsError(f"{where} {name}: {pattern!r} would match every listing")
    return rule


def _check(cfg):
    for name, mode in cfg["sources"].items():
        if mode not in MODES:
            raise SettingsError(f"[sources] {name} is {mode!r}; use one of {', '.join(MODES)}")
    if cfg["schedule"]["holidays"] not in HOLIDAY_CALENDARS:
        raise SettingsError(f"[schedule] holidays should be one of {', '.join(HOLIDAY_CALENDARS)}")
    for d in cfg["schedule"]["skip_dates"]:
        # TOML reads 2027-12-24 without quotes as a date; text in the same form is accepted too.
        try:
            iso_day(str(d))
        except ValueError:
            raise SettingsError(f"[schedule] skip_dates: {d!r} is not a date (YYYY-MM-DD)") from None
    cfg["schedule"]["skip_dates"] = [str(d) for d in cfg["schedule"]["skip_dates"]]
    names = [r["name"] for r in cfg["rules"]]
    if len(set(names)) != len(names):
        raise SettingsError("two rules have the same name")
    geography = cfg["geography"]
    if geography["filter"] and not (geography["countries"] and geography["iso3"]):
        raise SettingsError("[geography] filter is on, so both countries and iso3 must be filled in "
                            "(some sources give names, others codes)")
    for name in ("iso3", "extra_embassy_codes"):
        for code in geography[name]:
            if not re.fullmatch(r"[A-Za-z]{3}", code):
                raise SettingsError(f"[geography] {name}: {code!r} is not a three-letter code")
    if not cfg["organisation"]["user_agent"].isascii():
        raise SettingsError("[organisation] user_agent should use only plain English letters, digits and symbols")
    bad = [t for t in cfg["reliefweb"]["job_types"] if t not in JOB_TYPES]
    if bad or not cfg["reliefweb"]["job_types"]:
        raise SettingsError(f"[reliefweb] job_types should list one or both of {', '.join(JOB_TYPES)}")
    if cfg["sources"]["grantsgov"] != "off" and not cfg["grantsgov"]["agency_codes"]:
        raise SettingsError("[grantsgov] agency_codes is empty, so no listing would ever match; "
                            "list some codes or set the source to off")
    if cfg["sources"]["samgov"] != "off" and not (
            cfg["samgov"]["departments"] or cfg["samgov"]["offices"] or geography["countries"] or geography["iso3"]):
        raise SettingsError("[samgov] has no departments or offices, and [geography] has no countries, so no "
                            "notice would ever match; list some or set the source to off")
    if cfg["sources"]["samgov"] != "off" and not re.fullmatch(r"[A-Za-z0-9]+", cfg["samgov"]["service_codes"]):
        raise SettingsError("[samgov] service_codes should be letters such as ABFGQRU")
    if not re.fullmatch(r"[A-Za-z0-9]+", cfg["undp"]["feed"]):
        raise SettingsError("[undp] feed should be a feed code such as rss, HQ or RAS")
    for group in cfg["scoring"]["extra_donor_names"]:
        if not isinstance(group, list) or not all(isinstance(n, str) and n.strip() for n in group):
            raise SettingsError("[scoring] extra_donor_names should be a list of lists of names")


def load(path=None):
    """Return (settings, error message or None). On error the neutral defaults are returned."""
    path = Path(path or PATH)
    try:
        if not path.exists():
            raise SettingsError(f"{path.name} not found; copy settings.example.toml to settings.toml and fill it in")
        return merge(tomllib.loads(path.read_text(encoding="utf-8-sig"))), None
    except (SettingsError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        return merge({"sources": {"grantsgov": "off"}}), f"{path.name}: {exc}"


CFG, ERROR = load()
USER_AGENT = f"Mozilla/5.0 (compatible; {CFG['organisation']['user_agent']}/1.0)"


def capabilities_path():
    path = Path(CFG["organisation"]["capabilities_path"])
    return path if path.is_absolute() else ROOT / path


def sources_in(mode):
    return [s for s in SOURCE_NAMES if CFG["sources"][s] == mode]
