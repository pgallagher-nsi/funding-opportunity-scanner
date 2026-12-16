"""Settings file: the example is valid, and mistakes are reported instead of being ignored."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import settings  # noqa: E402


class SettingsTests(unittest.TestCase):
    def fails(self, raw, part):
        with self.assertRaises(settings.SettingsError) as ctx:
            settings.merge(raw)
        self.assertIn(part, str(ctx.exception))

    def test_example_file_loads(self):
        cfg, error = settings.load(ROOT / "settings.example.toml")
        self.assertIsNone(error)
        self.assertFalse(cfg["geography"]["filter"])
        self.assertEqual(cfg["sources"], {"reliefweb": "live", "grantsgov": "live", "worldbank": "trial",
                                          "undp": "off", "samgov": "off"})

    def test_example_names_every_setting(self):
        import tomllib
        raw = tomllib.loads((ROOT / "settings.example.toml").read_text(encoding="utf-8"))
        for section, values in settings.DEFAULTS.items():
            self.assertIn(section, raw)
            if isinstance(values, dict):
                self.assertEqual(set(raw[section]), set(values), section)
        self.assertEqual(set(raw["rules"][0]), set(settings.RULE_FIELDS))

    def test_missing_and_broken_files_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.toml"
            self.assertIn("copy settings.example.toml", settings.load(path)[1])
            path.write_text("[sources\nreliefweb = live", encoding="utf-8")
            self.assertIsNotNone(settings.load(path)[1])

    def test_misspelt_names_and_wrong_types(self):
        self.fails({"geografy": {}}, "unknown section")
        self.fails({"geography": {"filtre": True}}, "unknown setting [geography] filtre")
        self.fails({"geography": {"filter": "yes"}}, "true or false")
        self.fails({"grantsgov": {"agency_codes": "DOS"}}, "a list")
        self.fails({"sources": {"undp": "on"}}, "live, trial, off")
        self.fails({"schedule": {"skip_dates": ["soon"]}}, "not a date")

    def test_settings_that_would_find_nothing(self):
        self.fails({}, "agency_codes is empty")
        ok = {"grantsgov": {"agency_codes": ["DOS"]}}
        self.fails({**ok, "geography": {"filter": True, "countries": ["Peru"]}}, "both countries and iso3")
        self.fails({**ok, "sources": {"samgov": "trial"}}, "[samgov]")
        self.fails({**ok, "reliefweb": {"job_types": []}}, "job_types")

    def test_rules(self):
        ok = {"grantsgov": {"agency_codes": ["DOS"]}}
        rule = {"name": "R", "fires_when": "x"}
        self.assertEqual(settings.merge({**ok, "rules": [rule]})["rules"][0]["wording"], [])
        self.fails({**ok, "rules": [{"name": "R"}]}, "fires_when")
        self.fails({**ok, "rules": [rule, rule]}, "same name")
        self.fails({**ok, "rules": [{**rule, "wording": ["("]}]}, "not a valid pattern")
        for pattern in ("a*", ".", r"\b"):
            self.fails({**ok, "rules": [{**rule, "wording": [pattern]}]}, "match every listing")
        settings.merge({**ok, "rules": [{**rule, "wording": ["(?i)peru", "(?P<x>a)b", "(?P<x>c)d"]}]})

    def test_values_that_would_never_match(self):
        ok = {"grantsgov": {"agency_codes": ["DOS"]}}
        self.fails({**ok, "geography": {"iso3": ["VN"]}}, "three-letter code")
        self.fails({**ok, "geography": {"countries": ["Peru "]}}, "space at the start or end")
        settings.merge({**ok, "geography": {"region_words": ["asia "]}, "evaluation": {"sector_words": ["aid "]}})
        self.fails({**ok, "schedule": {"skip_dates": ["20271224"]}}, "not a date")
        self.fails({**ok, "sources": {"samgov": "live"}, "samgov": {"departments": ["X"], "service_codes": ""}},
                   "service_codes")
        self.fails({**ok, "organisation": {"user_agent": "Scanner \u2013 test"}}, "user_agent")


if __name__ == "__main__":
    unittest.main()
