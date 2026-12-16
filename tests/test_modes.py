"""Live, trial and off: what each source mode fetches, publishes and remembers.

The whole run (fetch, validate, publish) happens in a temporary folder with fake sources and a
fake SharePoint, so nothing is read from or sent to the network.
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import graph  # noqa: E402
import pipeline  # noqa: E402
import scan  # noqa: E402
import settings  # noqa: E402
import sources  # noqa: E402
import trial  # noqa: E402
from common import read_json, write_json  # noqa: E402
from sources import grantsgov, reliefweb, samgov, undp, worldbank  # noqa: E402

MONDAY = "2027-01-04"


def listing(key, source_type, **kw):
    base = {"key": key, "source_type": source_type, "source_id": key, "title": f"Reading survey {key}",
            "url": f"https://example.org/{key}", "issuing_org": "Example Agency", "countries": ["Bolivia"],
            "posted": "2027-01-03", "deadline": None, "deadline_estimated": False, "max_funding": None,
            "agency_code": None, "opp_status": "posted", "eligibility": None, "text": "Invented text.",
            "text_truncated": False}
    base.update(kw)
    return base


def score_all(folder, **kw):
    doc = read_json(folder / "candidates.json")
    write_json(folder / "scores.json", {"scores": [
        {"key": c["key"], "tier": "Possible fit", "rules_fired": [], "rationale": "Reading survey open to firms.",
         "flags": [], "donor": "Not stated", "countries": c["countries"] or kw.get("countries", []),
         "max_funding": None, "deadline_note": None} for c in doc["candidates"]]})


class Run(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "rubric.md").write_text("Invented rubric", encoding="utf-8")
        with zipfile.ZipFile(self.root / "cap.docx", "w") as z:
            z.writestr("word/document.xml", "<w:p ><w:t>What we do</w:t></w:p>")
        self.sent, self.items, self.today = [], [], MONDAY
        self.windows = {}        # source -> start dates it was asked for
        self.patch(scan, ROOT=self.root, RUNS=self.root / "runs", STATE_PATH=self.root / "state.json",
                   local_now=lambda: datetime.fromisoformat(f"{self.today}T06:30:00").astimezone(),
                   utc_now=lambda: datetime.fromisoformat(f"{self.today}T12:00:00+00:00"),
                   load_env=lambda: None)
        self.patch(pipeline, STATE_PATH=self.root / "state.json")
        self.patch(trial, TRIAL_STATE=self.root / "trial_state.json")
        self.patch(settings, capabilities_path=lambda: self.root / "cap.docx")
        self.patch(graph, find_item_by_key=lambda key: None, item_link=lambda i: f"https://example.org/item/{i}",
                   create_item=lambda f: self.items.append(f) or str(len(self.items)),
                   list_info=lambda: {"web_url": "https://example.org/list"},
                   send_mail=lambda subject, html, to: self.sent.append((subject, html, to)))
        self.wb = [listing("WB-1", "World Bank"), listing("WB-2", "World Bank", countries=["Fiji"]),
                   listing("WB-3", "World Bank", countries=[])]
        self.rw = [listing("RW-1", "ReliefWeb consultancy")]
        self.patch(sources, days_ahead_of_washington=lambda now=None: 0)        # wherever the tests run
        # The fakes respect the dates they are given, as the real sources do.
        self.patch(reliefweb, fetch=lambda since, until=None: self.posted("reliefweb", self.rw, since))
        self.patch(grantsgov, fetch=lambda since, **kw: self.posted("grantsgov", [], since.isoformat()))
        self.patch(worldbank, fetch=lambda since, status=None: self.posted("worldbank", self.wb, since))
        self.patch(undp, fetch=lambda since: self.posted(
            "undp", [listing("UNDP-1", "UNDP", title_only=True)], since))
        self.patch(samgov, fetch=lambda first, last, max_calls=None: (
            [listing("SAM-1", "SAM.gov", set_aside=True)],
            {"days_covered": ["2027-01-01"], "days_missed": ["2027-01-02"], "last_day_covered": "2027-01-01",
             "rate_limited": True}))
        env = mock.patch.dict(os.environ, {"SAM_API_KEY": "test-key-not-real", "SAM_API_KEY_CREATED": MONDAY,
                                           "RECIPIENTS": "a@example.org", "PILOT": "0"})
        env.start()
        self.addCleanup(env.stop)

    def posted(self, name, items, since):
        self.windows.setdefault(name, []).append(since[:10])
        return [dict(c) for c in items if c["posted"] >= since[:10]]

    def patch(self, module, **names):
        for name, value in names.items():
            p = mock.patch.object(module, name, value)
            p.start()
            self.addCleanup(p.stop)

    def modes(self, **modes):
        p = mock.patch.dict(settings.CFG["sources"], modes)
        p.start()
        self.addCleanup(p.stop)

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            scan.main(list(args))
        return out.getvalue().strip().splitlines()[-1]

    def folder(self, *parts):
        return self.root.joinpath("runs", MONDAY, *parts)

    def keys(self, *parts):
        return [c["key"] for c in read_json(self.folder(*parts, "candidates.json"))["candidates"]]

    def publish_live(self, day=MONDAY, *fetch_args):
        self.today = day
        self.assertIn("STATUS: OK", self.cli("fetch", *fetch_args))
        score_all(self.root / "runs" / day, countries=["Fiji"])
        self.assertIn("STATUS: OK", self.cli("validate"))
        self.assertIn("STATUS: OK published", self.cli("publish"))

    def test_live_and_trial_are_kept_apart(self):
        self.modes(worldbank="trial", undp="off", samgov="off")
        self.publish_live()
        self.assertEqual(self.keys(), ["RW-1"])
        self.assertIn("STATUS: OK", self.cli("trial-fetch", "--run-date", MONDAY))
        self.assertEqual(self.keys("trial"), ["WB-1", "WB-3"])       # WB-2 is outside the focus area
        score_all(self.folder("trial"))
        self.assertIn("nothing published", self.cli("trial-validate", "--run-date", MONDAY))
        self.assertEqual([i["SourceKey"] for i in self.items], ["RW-1"])
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("WB-1", read_json(self.root / "state.json")["seen"])

    def test_all_sources_live(self):
        self.modes(worldbank="live", undp="live", samgov="live")
        self.publish_live()
        self.assertEqual([i["SourceKey"] for i in self.items], ["RW-1", "WB-1", "UNDP-1", "SAM-1"])
        flags = {i["SourceKey"]: i["Flags"] for i in self.items}
        self.assertEqual((flags["UNDP-1"], flags["SAM-1"]), ("Title only", "Small-business set-aside"))
        state = read_json(self.root / "state.json")
        self.assertEqual(state["samgov_last_day"], "2027-01-01")     # the missed day is due next time
        self.assertTrue(state["seen"]["WB-2"]["left_out"])           # dropped before scoring
        self.assertTrue(state["seen"]["WB-3"]["left_out"])           # dropped after scoring
        html = self.sent[0][1]
        self.assertIn("ReliefWeb, Grants.gov, World Bank, UNDP, SAM.gov", html)
        self.assertIn("2 listings located only outside Latin America were left out", html)
        self.assertIn("1 day(s) left for the next run", html)        # shown even when PILOT=0
        self.assertIn("SKIP no source is set to trial", self.cli("trial-fetch"))

    def test_next_run_skips_what_was_published_or_left_out(self):
        self.modes(worldbank="live", undp="live", samgov="live")
        self.publish_live()
        self.today = "2027-01-05"
        self.assertIn("OK 0 candidate(s), 0 left out", self.cli("fetch"))
        self.assertEqual(self.windows["worldbank"], ["2027-01-01", "2027-01-03"])   # one day of overlap
        self.assertEqual(self.windows["reliefweb"], ["2027-01-01", "2027-01-04"])

    def test_next_run_catches_up_after_missed_days(self):
        self.modes(worldbank="live", undp="off", samgov="off")
        self.publish_live()
        self.rw.append(listing("RW-2", "ReliefWeb tender", posted="2027-01-05"))
        self.wb.append(listing("WB-4", "World Bank", posted="2027-01-05"))
        self.publish_live("2027-01-08")
        self.assertEqual([i["SourceKey"] for i in self.items][-2:], ["RW-2", "WB-4"])

    def test_a_source_that_was_off_catches_up(self):
        self.modes(worldbank="live", undp="off", samgov="off")
        self.publish_live()
        self.wb.append(listing("WB-4", "World Bank", posted="2027-01-05"))
        self.modes(worldbank="off")
        self.publish_live("2027-01-06")
        self.publish_live("2027-01-07")
        self.modes(worldbank="live")
        self.publish_live("2027-01-08")
        self.assertIn("WB-4", [i["SourceKey"] for i in self.items])

    def test_back_fill_with_a_gap_does_not_hide_the_gap(self):
        self.modes(worldbank="live", undp="off", samgov="live")
        self.publish_live()
        self.wb.append(listing("WB-4", "World Bank", posted="2027-01-05"))
        self.publish_live("2027-01-07", "--since", "2027-01-06", "--until", "2027-01-07")
        state = read_json(self.root / "state.json")
        self.assertEqual(state["covered"]["worldbank"], MONDAY)
        self.assertEqual(state["samgov_last_day"], "2027-01-01")
        self.publish_live("2027-01-08")
        self.assertIn("WB-4", [i["SourceKey"] for i in self.items])

    def test_back_fill_with_a_future_end_date_does_not_hide_later_listings(self):
        self.modes(worldbank="live", undp="off", samgov="off")
        self.publish_live(MONDAY, "--since", "2027-01-01", "--until", "2027-01-31")
        self.rw.append(listing("RW-2", "ReliefWeb tender", posted="2027-01-06"))
        self.wb.append(listing("WB-4", "World Bank", posted="2027-01-06"))
        self.publish_live("2027-01-07")
        self.assertEqual([i["SourceKey"] for i in self.items][-2:], ["RW-2", "WB-4"])

    def test_failed_trial_source_catches_up(self):
        self.modes(worldbank="trial", undp="trial", samgov="off")
        works = worldbank.fetch

        def down(since, status=None):
            raise RuntimeError("HTTP 503")
        for day, fetch in ((MONDAY, works), ("2027-01-05", down), ("2027-01-06", down), ("2027-01-07", works)):
            self.today = day
            if day == "2027-01-05":
                self.wb.append(listing("WB-4", "World Bank", posted="2027-01-05"))
            with mock.patch.object(worldbank, "fetch", fetch):
                self.assertIn("STATUS: OK", self.cli("trial-fetch"))
            score_all(self.root / "runs" / day / "trial")
            self.assertIn("STATUS: OK", self.cli("trial-validate"))
        self.assertIn("WB-4", read_json(self.root / "trial_state.json")["seen"])

    def test_first_sam_run_without_allowance_starts_from_the_same_day_next_time(self):
        self.patch(samgov, fetch=lambda first, last, max_calls=None: (
            [], {"days_covered": [], "days_missed": [first, last], "last_day_covered": None, "rate_limited": True}))
        self.modes(worldbank="off", undp="off", samgov="live")
        self.publish_live()
        self.assertEqual(read_json(self.root / "state.json")["samgov_last_day"], "2026-12-31")

    def fail_then_recover(self, next_day, broken):
        """Publish fails at `broken`; the whole task then runs again. Returns the second email."""
        self.modes(worldbank="off", undp="off", samgov="off")
        self.rw.append(listing("RW-2", "ReliefWeb tender"))
        self.cli("fetch")
        score_all(self.folder())
        self.cli("validate")
        with mock.patch.object(graph, broken, mock.Mock(side_effect=self.failures)):
            self.assertIn("STATUS: FAIL publish", self.cli("publish"))
        updated = []
        self.patch(graph, update_item=lambda item_id, fields: updated.append((item_id, fields["SourceKey"])))
        self.publish_live(next_day)
        self.assertFalse([k for k, v in read_json(self.root / "state.json")["seen"].items() if "email_pending" in v])
        return updated, self.sent[-1][1]

    def test_publish_failing_part_way_still_emails_everything(self):
        self.failures = ["1", RuntimeError("HTTP 503")]
        for day in (MONDAY, "2027-01-05"):
            with self.subTest(day):
                self.setUp()
                updated, html = self.fail_then_recover(day, "create_item")
                self.assertEqual(updated, [("1", "RW-1")])                        # no duplicate item
                self.assertEqual([i["SourceKey"] for i in self.items], ["RW-2"])
                self.assertIn("https://example.org/RW-1", html)
                self.assertIn("https://example.org/RW-2", html)

    def test_email_failing_is_sent_again(self):
        self.failures = [RuntimeError("HTTP 503")]
        updated, html = self.fail_then_recover("2027-01-05", "send_mail")
        self.assertEqual([k for _, k in updated], ["RW-1", "RW-2"])
        self.assertIn("https://example.org/RW-1", html)

    def test_forecast_now_posted_survives_a_failed_email(self):
        self.modes(worldbank="off", undp="off", samgov="off")
        gg = listing("GG-1", "Grants.gov", countries=[], opp_status="forecasted")
        self.patch(grantsgov, fetch=lambda since, **kw: [dict(gg)])
        self.patch(graph, update_item=lambda *a: None)
        self.publish_live()
        gg["opp_status"] = "posted"
        self.today = "2027-01-05"
        self.cli("fetch")
        score_all(self.root / "runs" / self.today)
        self.cli("validate")
        with mock.patch.object(graph, "send_mail", side_effect=RuntimeError("HTTP 503")):
            self.assertIn("STATUS: FAIL publish", self.cli("publish"))
        self.publish_live("2027-01-06")
        self.assertIn("Now posted", self.sent[-1][1])
        self.today = "2027-01-07"
        self.assertIn("OK 0 candidate(s)", self.cli("fetch"))

    def test_missing_env_value_gives_a_status_line(self):
        def needs_key(since, until=None):
            raise SystemExit("ERROR: RELIEFWEB_APPNAME is not set. Add it to .env (see .env.example).")
        self.patch(reliefweb, fetch=needs_key)
        self.assertEqual(self.cli("fetch"), "STATUS: FAIL fetch: RELIEFWEB_APPNAME is not set. "
                                            "Add it to .env (see .env.example).")

    def test_grants_gov_page_limit_is_in_the_email(self):
        self.modes(worldbank="off", undp="off", samgov="off")

        def capped(since, status=None, **kw):
            status["note"] = "page limit reached"
            return []
        self.patch(grantsgov, fetch=capped)
        self.publish_live()
        self.assertIn("Grants.gov: page limit reached", self.sent[0][1])

    def test_publish_refuses_trial_listings(self):
        self.modes(worldbank="live", undp="off", samgov="off")
        self.cli("fetch")
        score_all(self.folder())
        self.cli("validate")
        self.modes(worldbank="trial")                   # changed between fetch and publish
        self.assertEqual(self.cli("publish"), "STATUS: FAIL publish: not set to live in settings.toml: World Bank")
        final = read_json(self.folder("final.json"))
        write_json(self.folder("final.json"), dict(final, trial=True, records=[]))
        self.assertIn("this is a trial run", self.cli("publish"))
        self.assertEqual((self.items, self.sent), ([], []))
        with self.assertRaises(SystemExit):
            self.cli("publish", "--run-date", f"{MONDAY}/trial")

    def test_no_live_source_is_a_skip_so_the_trial_still_runs(self):
        self.modes(reliefweb="off", grantsgov="off", worldbank="trial", undp="off", samgov="off")
        self.assertEqual(self.cli("fetch"), "STATUS: SKIP no source is set to live in settings.toml")
        self.assertIn("STATUS: OK", self.cli("trial-fetch"))

    def test_failed_live_source_stops_the_run(self):
        self.modes(worldbank="live", undp="off", samgov="off")

        def boom(since, status=None):
            raise RuntimeError("HTTP 503")
        self.patch(worldbank, fetch=boom)
        self.assertEqual(self.cli("fetch", "--run-date", MONDAY), "STATUS: FAIL fetch: HTTP 503")
        self.assertFalse(self.folder("candidates.json").exists())

    def test_failed_trial_source_does_not_stop_the_others(self):
        self.modes(reliefweb="trial", worldbank="trial", undp="off", samgov="off")

        def boom(since, until=None):
            raise SystemExit("ERROR: RELIEFWEB_APPNAME is not set")
        self.patch(reliefweb, fetch=boom)
        status = self.cli("trial-fetch", "--run-date", MONDAY)
        self.assertIn("STATUS: OK", status)
        self.assertIn("failed: ReliefWeb", status)

    def test_trial_source_cannot_enter_the_live_run(self):
        self.modes(worldbank="trial")
        self.assertIn("FAIL fetch: not live", self.cli("fetch", "--sources", "worldbank", "--run-date", MONDAY))
        self.assertIn("STATUS: OK", self.cli("fetch", "--sources", "worldbank", "--since", "2026-12-01", "--no-state",
                                             "--out", "eval/pool.json"))
        self.assertIn("FAIL fetch: --out", self.cli("fetch", "--sources", "worldbank", "--out",
                                                    f"runs/{MONDAY}/candidates.json"))

    def test_scoring_rules_travel_with_the_candidates(self):
        self.modes(worldbank="off", undp="off", samgov="off")
        self.cli("fetch", "--run-date", MONDAY)
        rules = read_json(self.folder("candidates.json"))["top_tier_rules"]
        self.assertEqual(rules[0]["name"], "Community libraries")
        self.assertEqual(set(rules[0]), {"name", "fires_when"})

    def test_unfinished_rubric_or_settings_stop_the_run(self):
        (self.root / "rubric.md").write_text("Sectors: [FILL IN: your sectors]", encoding="utf-8")
        self.assertIn("1 [FILL IN] place", self.cli("fetch", "--run-date", MONDAY))
        self.assertIn("1 [FILL IN] place", self.cli("trial-fetch", "--run-date", MONDAY))
        self.patch(settings, ERROR="settings.toml: unknown section [x]")
        self.assertEqual(self.cli("fetch"), "STATUS: FAIL settings: settings.toml: unknown section [x]")
        with mock.patch.dict(os.environ, {"ALERT_EMAIL": "a@example.org"}):
            self.assertEqual(self.cli("alert", "--message", "x"), "STATUS: OK alert sent")

    def test_skip_days(self):
        for day, part in (("2027-01-02", "weekend"), ("2027-01-18", "Martin Luther King"), ("2027-04-02", "skip_dates")):
            self.patch(scan, local_now=lambda d=day: datetime.fromisoformat(f"{d}T06:30:00").astimezone())
            self.assertIn(part, self.cli("fetch"))
            self.assertIn("SKIP", self.cli("trial-fetch"))


if __name__ == "__main__":
    unittest.main()
