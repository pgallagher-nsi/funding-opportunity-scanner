"""
Offline tests for World Bank, UNDP and SAM.gov, and for the trial commands.

No network: every fetcher is given a fake page or opener.
Run:  py -m unittest discover -s tests -v      (from the repo root)
"""

import json
import os
import sys
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import geo  # noqa: E402
import pipeline  # noqa: E402
import sources  # noqa: E402
import trial  # noqa: E402
from sources import grantsgov, samgov, undp, worldbank  # noqa: E402


class GrantsGovReply(unittest.TestCase):
    since = datetime(2026, 12, 14).date()

    def test_changed_reply_is_an_error(self):
        for reply in ({}, {"data": {}}, {"data": {"hitCount": 900, "oppHits": []}}):
            with mock.patch.object(grantsgov, "http_json", return_value=reply), self.assertRaises(RuntimeError):
                grantsgov.search(self.since)

    def test_end_of_the_list_is_not_an_error(self):
        pages = [{"data": {"hitCount": 1, "oppHits": [{"openDate": "12/15/2026", "agencyCode": "DOS-ECU"}]}},
                 {"data": {"hitCount": 1, "oppHits": []}}]
        with mock.patch.object(grantsgov, "http_json", side_effect=pages):
            self.assertEqual(len(grantsgov.search(self.since)), 1)

    def test_page_limit_is_noted(self):
        page, status = {"data": {"hitCount": 900, "oppHits": [{"openDate": "12/15/2026"}]}}, {}
        with mock.patch.object(grantsgov, "http_json", return_value=page):
            grantsgov.search(self.since, max_pages=2, status=status)
        self.assertIn("page limit (2) reached", status["note"])


class WorldBankReply(unittest.TestCase):
    def test_changed_reply_is_an_error(self):
        for reply in ({"total": 1500}, {"total": 0, "procnotices": []}):
            with self.assertRaises(RuntimeError):
                worldbank.fetch("2026-12-14", page_fn=lambda offset, r=reply: r)

    def test_page_limit_is_noted(self):
        status = {}
        page = {"total": 99999, "procnotices": [{"id": "OP1", "notice_type": "Request for Expression of Interest",
                                                 "noticedate": "15-Dec-2026"}]}
        worldbank.fetch("2026-12-14", page_fn=lambda offset: page, status=status)
        self.assertIn("page limit reached", status["note"])


# ---------------------------------------------------------------------------
# World Bank
# ---------------------------------------------------------------------------

def wb_notice(i, date="15-Dec-2026", **kw):
    n = {"id": f"OP{i:08d}", "notice_type": "Request for Expression of Interest", "noticedate": date,
         "project_ctry_name": "Bolivia", "project_id": "P1", "project_name": "Education Project",
         "bid_description": f"Baseline survey {i}", "procurement_method_name": "Quality And Cost-Based Selection",
         "submission_deadline_date": "2027-01-10T00:00:00Z", "contact_organization": "Ministry of Education",
         "notice_lang_name": "English", "notice_text": "<p>The <b>World Bank</b> finances this project.</p>"}
    n.update(kw)
    return n


class WorldBankTests(unittest.TestCase):
    def test_normalise(self):
        c = worldbank.normalise(wb_notice(1))
        self.assertEqual(c["key"], "WB-OP00000001")
        self.assertEqual(c["source_type"], "World Bank")
        self.assertEqual(c["posted"], "2026-12-15")
        self.assertEqual(c["deadline"], "2027-01-10")
        self.assertEqual(c["countries"], ["Bolivia"])
        self.assertIn("World Bank finances", c["text"])
        self.assertNotIn("<b>", c["text"])
        self.assertIn("Quality And Cost-Based Selection", c["eligibility"])
        self.assertTrue(c["url"].endswith("/procurement-detail/OP00000001"))

    def test_fetch_stops_at_window_start(self):
        page = {"total": 3, "procnotices": [wb_notice(1, "15-Dec-2026"), wb_notice(2, "12-Dec-2026"),
                                            wb_notice(3, "01-Dec-2026")]}
        calls = []
        out = worldbank.fetch("2026-12-10", page_fn=lambda off: calls.append(off) or page)
        self.assertEqual([c["key"] for c in out], ["WB-OP00000001", "WB-OP00000002"])
        self.assertEqual(calls, [0])

    def test_fetch_skips_other_notice_types(self):
        page = {"total": 1, "procnotices": [wb_notice(1, notice_type="Contract Award")]}
        self.assertEqual(worldbank.fetch("2026-12-01", page_fn=lambda off: page), [])

    def test_bad_date(self):
        self.assertIsNone(worldbank.notice_date("2026-12-15"))


# ---------------------------------------------------------------------------
# UNDP
# ---------------------------------------------------------------------------

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:undp="https://procurement-notices.undp.org/"><channel>
<item><title>Baseline survey - ECUADOR</title><description>Application Deadline: 2027-01-08</description>
<link>https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=10001</link>
<date>2026-12-16T00:00:00-05:00</date><subject>Baseline survey for village clinics</subject>
<area_desc>Services</area_desc><duty_station_cty>ECUADOR  </duty_station_cty>
<deadline>2027-01-08T09:47:00-05:00</deadline></item>
<item><title>Old notice - CHILE</title><link>https://procurement-notices.undp.org/view_notice.cfm?notice_id=1</link>
<date>2022-03-01T00:00:00-05:00</date><duty_station_cty>CHILE</duty_station_cty></item>
</channel></rss>"""

PAGE = """<html><head><script>var tracking = 'x';</script></head><body><nav>Menu Home About Us</nav>
<main><div class="postMetadata"><h6>Office</h6><p>UNDP-ECU - ECUADOR</p></div>
<div class="postContent"><h2>Introduction</h2><p>""" + "Detailed terms of reference. " * 20 + """</p></div></main>
<footer>Footer links</footer></body></html>"""


class UndpTests(unittest.TestCase):
    def fake_get(self, pages):
        def get(url):
            if url == undp.FEED_URL:
                return FEED
            if url in pages:
                if isinstance(pages[url], Exception):
                    raise pages[url]
                return pages[url]
            raise AssertionError(f"unexpected URL {url}")
        return get

    def test_feed_window_and_page_text(self):
        link = "https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=10001"
        out = undp.fetch("2026-12-10", get=self.fake_get({link: PAGE}))
        self.assertEqual(len(out), 1)                     # the 2022 notice is outside the window
        c = out[0]
        self.assertEqual(c["key"], "UNDP-G10001")
        self.assertEqual(c["countries"], ["Ecuador"])
        self.assertEqual(c["deadline"], "2027-01-08")
        self.assertEqual(c["title"], "Baseline survey for village clinics")
        self.assertFalse(c["title_only"])
        self.assertIn("Detailed terms of reference", c["text"])
        for noise in ("tracking", "Menu Home", "Footer links"):
            self.assertNotIn(noise, c["text"])

    def test_page_failure_keeps_title_only(self):
        link = "https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=10001"
        with mock.patch("builtins.print"):
            out = undp.fetch("2026-12-10", get=self.fake_get({link: RuntimeError("HTTP 503")}))
        self.assertTrue(out[0]["title_only"])
        self.assertIn("Baseline survey", out[0]["text"])

    def test_notice_id(self):
        self.assertEqual(undp.notice_id("x/view_notice.cfm?notice_id=20002"), "N20002")
        self.assertEqual(undp.notice_id("x/view_negotiation.cfm?nego_id=5"), "G5")
        self.assertIsNone(undp.notice_id("x/other.cfm"))


# ---------------------------------------------------------------------------
# SAM.gov
# ---------------------------------------------------------------------------

def sam_op(i, **kw):
    o = {"noticeId": f"n{i}", "title": f"Evaluation services {i}", "type": "Solicitation", "baseType": "Solicitation",
         "fullParentPathName": "STATE, DEPARTMENT OF.STATE, DEPARTMENT OF.EXAMPLE OFFICE",
         "postedDate": "2026-12-15", "responseDeadLine": "2027-01-15T17:00:00-05:00", "naicsCode": "541611",
         "classificationCode": "R499", "typeOfSetAside": None, "typeOfSetAsideDescription": None,
         "placeOfPerformance": {"country": {"code": "USA", "name": "UNITED STATES"}},
         "description": f"https://api.sam.gov/prod/opportunities/v1/noticedesc?noticeid=n{i}"}
    o.update(kw)
    return o


class SamRelevanceTests(unittest.TestCase):
    def test_listed_department_service_kept(self):
        self.assertEqual(samgov.relevance(sam_op(1)), "Agency on the settings list")

    def test_focus_place_of_performance_kept(self):
        o = sam_op(1, fullParentPathName="DEPT OF DEFENSE.ARMY",
                   placeOfPerformance={"country": {"code": "PER", "name": "PERU"}})
        self.assertEqual(samgov.relevance(o), "Place of performance in Latin America")

    def test_dropped(self):
        self.assertIsNone(samgov.relevance(sam_op(1, type="Award Notice")))
        self.assertIsNone(samgov.relevance(sam_op(1, classificationCode="6509")))          # goods
        self.assertIsNone(samgov.relevance(sam_op(1, classificationCode="Z1FZ")))          # construction
        self.assertIsNone(samgov.relevance(sam_op(1, placeOfPerformance={"country": {"code": "IDN"}})))
        self.assertIsNone(samgov.relevance(sam_op(1, fullParentPathName="VETERANS AFFAIRS, DEPARTMENT OF")))

    def test_title_naming_a_focus_country_kept(self):
        o = sam_op(1, fullParentPathName="HEALTH AND HUMAN SERVICES", title="Health survey in Bolivia")
        self.assertEqual(samgov.relevance(o), "Title names a country in Latin America")

    def test_set_aside_flagged(self):
        c = samgov.normalise(sam_op(1, typeOfSetAside="SBA", typeOfSetAsideDescription="Total Small Business"))
        self.assertTrue(c["set_aside"])
        self.assertIn("for-profit small businesses only", c["eligibility"])
        self.assertEqual(c["key"], "SAM-n1")
        self.assertEqual(c["url"], "https://sam.gov/opp/n1/view")


class FakeSam:
    """Stands in for SAM.gov: pages of search results per day, then descriptions."""

    def __init__(self, per_day, limit_after=None):
        self.per_day, self.limit_after, self.urls = per_day, limit_after, []

    def __call__(self, url):
        self.urls.append(url)
        if self.limit_after is not None and len(self.urls) > self.limit_after:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        if "noticedesc" in url:
            return json.dumps({"description": "<p>Full statement of work.</p>"})
        day = url.split("postedFrom=")[1].split("&")[0].replace("%2F", "/")
        ops = self.per_day.get(day, [])
        return json.dumps({"totalRecords": len(ops), "opportunitiesData": ops})


class SamFetchTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"SAM_API_KEY": "test-key-not-real"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_days_oldest_first_and_descriptions(self):
        fake = FakeSam({"12/14/2026": [sam_op(1)], "12/15/2026": [sam_op(2), sam_op(3, type="Award Notice")]})
        out, info = samgov.fetch("2026-12-14", "2026-12-15", max_calls=10, opener=fake)
        self.assertEqual([c["key"] for c in out], ["SAM-n1", "SAM-n2"])
        self.assertEqual(info["days_covered"], ["2026-12-14", "2026-12-15"])
        self.assertEqual(info["last_day_covered"], "2026-12-15")
        self.assertEqual(info["descriptions"], 2)
        self.assertIn("Full statement of work", out[0]["text"])
        self.assertFalse(out[0]["title_only"])
        self.assertIn("postedFrom=12%2F14%2F2026", fake.urls[0])

    def test_budget_leaves_days_for_next_run(self):
        fake = FakeSam({"12/14/2026": [sam_op(1)], "12/15/2026": [sam_op(2)]})
        out, info = samgov.fetch("2026-12-14", "2026-12-15", max_calls=1, opener=fake)
        self.assertEqual(info["days_covered"], ["2026-12-14"])
        self.assertEqual(info["days_missed"], ["2026-12-15"])
        self.assertTrue(out[0]["title_only"])              # no budget left for its description
        self.assertEqual(info["calls"], 1)

    def test_429_keeps_what_was_fetched(self):
        fake = FakeSam({"12/14/2026": [sam_op(1)]}, limit_after=1)
        out, info = samgov.fetch("2026-12-14", "2026-12-15", max_calls=10, opener=fake)
        self.assertTrue(info["rate_limited"])
        self.assertEqual(info["days_covered"], ["2026-12-14"])
        self.assertEqual([c["key"] for c in out], ["SAM-n1"])

    def test_key_never_in_error_message(self):
        def boom(url):
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        with self.assertRaises(RuntimeError) as ctx:
            samgov.fetch("2026-12-14", "2026-12-14", max_calls=5, opener=boom)
        self.assertNotIn("test-key-not-real", str(ctx.exception))
        self.assertNotIn("api_key", str(ctx.exception))

        def odd(url):
            raise ValueError(f"cannot open {url}")
        with mock.patch.object(samgov.time, "sleep"), self.assertRaises(ConnectionError) as ctx:
            samgov.fetch("2026-12-14", "2026-12-14", max_calls=5, opener=odd)
        self.assertNotIn("test-key-not-real", str(ctx.exception))

    def test_key_is_only_sent_to_sam_gov(self):
        fake = FakeSam({"12/14/2026": [sam_op(1, description="http://example.org/x?noticeid=n1")]})
        out, _ = samgov.fetch("2026-12-14", "2026-12-14", max_calls=5, opener=fake)
        self.assertTrue(out[0]["title_only"])
        self.assertFalse([u for u in fake.urls if "example.org" in u])

    def test_redirect_to_another_host_is_refused(self):
        handler, req = samgov._SameHost(), urllib.request.Request(samgov.SEARCH_URL + "?api_key=x")
        self.assertIsNone(handler.redirect_request(req, None, 302, "Found", {}, "https://elsewhere.example/?api_key=x"))
        self.assertIsNotNone(handler.redirect_request(req, None, 302, "Found", {}, samgov.API_HOST + "new?api_key=x"))

    def test_incomplete_reply_is_an_error(self):
        for reply in ({}, {"totalRecords": 1400}, {"totalRecords": 1400, "opportunitiesData": []}):
            with self.assertRaises(RuntimeError):
                samgov.fetch("2026-12-14", "2026-12-14", max_calls=5, opener=lambda url, r=reply: json.dumps(r))

    def test_one_bad_description_does_not_stop_the_run(self):
        fake = FakeSam({"12/14/2026": [sam_op(1), sam_op(2, description=None), sam_op(3)]})

        def flaky(url):
            if "noticeid=n1" in url:
                raise urllib.error.HTTPError(url, 503, "Unavailable", {}, None)
            return fake(url)
        out, _ = samgov.fetch("2026-12-14", "2026-12-14", max_calls=9, opener=flaky)
        self.assertEqual([c["title_only"] for c in out], [True, True, False])

    def test_search_is_retried_after_a_server_error(self):
        fake, tries = FakeSam({"12/14/2026": [sam_op(1)]}), []

        def flaky(url):
            tries.append(url)
            if len(tries) == 1:
                raise urllib.error.HTTPError(url, 502, "Bad gateway", {}, None)
            return fake(url)
        with mock.patch.object(samgov.time, "sleep"):
            out, info = samgov.fetch("2026-12-14", "2026-12-14", max_calls=9, opener=flaky)
        self.assertEqual((len(out), info["calls"]), (1, 3))

    def test_country_code_counts_when_the_name_is_spelt_differently(self):
        c = samgov.normalise(sam_op(1, placeOfPerformance={"country": {"code": "BOL", "name": "PLURINATIONAL BOLIVIA X"}}))
        c["countries"] = ["Somewhere"]
        self.assertIsNone(geo.exclusion_reason(c))


# ---------------------------------------------------------------------------
# Geography for World Bank, UNDP and SAM.gov
# ---------------------------------------------------------------------------

def trial_cand(source, countries, title="Baseline survey"):
    return {"key": "X-1", "source_type": source, "title": title, "text": "", "countries": countries,
            "agency_code": None}


class TrialGeoTests(unittest.TestCase):
    def test_kept(self):
        for countries in (["Bolivia"], ["Central America"], ["South America and Caribbean"],
                          ["Bolivia, Plurinational State of"], ["El Salvador"], ["World"], [],
                          ["United States"]):
            self.assertIsNone(geo.exclusion_reason(trial_cand("World Bank", countries)), countries)

    def test_dropped(self):
        for countries in (["Pakistan"], ["North America"], ["East Asia and Pacific"]):
            self.assertIsNotNone(geo.exclusion_reason(trial_cand("World Bank", countries)), countries)

    def test_title_names_a_focus_country_keeps(self):
        self.assertIsNone(geo.exclusion_reason(trial_cand("UNDP", ["Indonesia"], "Study in Bolivia")))

    def test_post_score_applies_to_untagged_trial(self):
        c = trial_cand("SAM.gov", [])
        self.assertIsNotNone(geo.post_score_reason(c, ["Indonesia"]))
        self.assertIsNone(geo.post_score_reason(c, ["Ecuador"]))

    def test_grants_gov_uses_the_issuer(self):
        gg = {"key": "GG-1", "source_type": "Grants.gov", "title": "x", "text": "", "countries": [],
              "agency_code": "DOS-IDN", "issuing_org": "U.S. Mission to Indonesia"}
        self.assertIsNotNone(geo.exclusion_reason(gg))
        self.assertIsNone(geo.post_score_reason(gg, ["Indonesia"]))


# ---------------------------------------------------------------------------
# Trial windows, flags, duplicates, sample
# ---------------------------------------------------------------------------

class TrialLogicTests(unittest.TestCase):
    def test_window_first_run_and_cap(self):
        self.assertEqual(sources.window_start({}, "undp", "2027-01-04"), "2027-01-01")
        self.assertEqual(sources.window_start({"covered": {"undp": "2026-12-16"}}, "undp", "2027-01-04"), "2026-12-28")
        self.assertEqual(sources.window_start({"covered": {"undp": "2027-01-04"}}, "undp", "2027-01-05"), "2027-01-03")
        self.assertEqual(sources.window_start({}, "undp", "2027-01-04", since="2026-12-28"), "2026-12-28")

    @mock.patch.object(sources, "days_ahead_of_washington", lambda now=None: 0)    # wherever the tests run
    def test_sam_days(self):
        self.assertEqual(sources.sam_days({"samgov_last_day": "2027-01-01"}, "2027-01-05"),
                         ("2027-01-02", "2027-01-04"))
        self.assertEqual(sources.sam_days({"samgov_last_day": "2026-12-15"}, "2027-01-04"),
                         ("2026-12-28", "2027-01-03"))
        first, last = sources.sam_days({"samgov_last_day": "2027-01-04"}, "2027-01-05")
        self.assertGreater(first, last)                    # nothing to fetch
        self.assertEqual(sources.sam_days({}, "2027-01-05", since="2026-12-01", until="2026-12-04"),
                         ("2026-12-01", "2026-12-03"))     # until is exclusive

    def test_sam_day_must_be_over_in_washington(self):
        def at(text):
            return sources.days_ahead_of_washington(datetime.fromisoformat(text))
        self.assertEqual(at("2027-01-05T06:30:00-05:00"), 0)
        self.assertEqual(at("2027-01-05T06:30:00+00:00"), 0)
        self.assertEqual(at("2027-01-05T06:30:00+11:00"), 1)
        self.assertEqual(at("2027-01-05T22:00:00-10:00"), 0)
        with mock.patch.object(sources, "days_ahead_of_washington", return_value=1):
            self.assertEqual(sources.sam_days({"samgov_last_day": "2027-01-01"}, "2027-01-05"),
                             ("2027-01-02", "2027-01-03"))

    def test_sam_key_warning(self):
        from datetime import date
        with mock.patch.dict(os.environ, {"SAM_API_KEY_CREATED": "2026-10-01"}):
            self.assertIn("days old", sources.sam_key_warning(date(2026, 12, 25)))
            self.assertIsNone(sources.sam_key_warning(date(2026, 11, 1)))

    def test_source_flags(self):
        self.assertEqual(pipeline.source_flags({"title_only": True, "set_aside": True}),
                         ["Title only", "Small-business set-aside"])
        self.assertEqual(pipeline.source_flags({}), [])

    def test_duplicate_of_live(self):
        cands = [{"key": "UNDP-G1", "title": "Final Evaluation of the Reading Project - Ecuador"}]
        trial.flag_against_main(cands, [("RW-9", trial._norm_title("Final evaluation of the reading project, Ecuador")),
                                         ("RW-8", trial._norm_title("Something else entirely"))])
        self.assertEqual(cands[0]["possible_duplicate_of"], ["RW-9"])
        self.assertTrue(cands[0]["duplicate_of_main"])

    def test_review_sample_spread(self):
        recs = []
        for i in range(60):
            tier = ["Strong fit", "Possible fit", "Low relevance", "Low relevance"][i % 4]
            src = ["World Bank", "UNDP", "SAM.gov"][i % 3]
            recs.append({"key": f"K{i}", "tier": tier, "source_type": src})
        sample = trial.pick_review_sample(recs, 20)
        self.assertEqual(len(sample), 20)
        self.assertEqual(len({r["key"] for r in sample}), 20)
        tiers = [r["tier"] for r in sample]
        self.assertEqual(tiers.count("Strong fit"), 7)
        self.assertEqual(tiers.count("Possible fit"), 7)
        self.assertEqual(len({r["source_type"] for r in sample}), 3)

    def test_review_sample_small_pool(self):
        recs = [{"key": f"K{i}", "tier": "Low relevance", "source_type": "UNDP"} for i in range(5)]
        self.assertEqual(len(trial.pick_review_sample(recs, 20)), 5)

    def test_agreement(self):
        pairs = [("Strong fit", "Strong fit"), ("Strong fit", "Low relevance"), ("Low relevance", "Low relevance")]
        a = trial.agreement(pairs)
        self.assertEqual(a["n"], 3)
        self.assertAlmostEqual(a["exact"], 2 / 3)
        self.assertEqual(a["critical_misses"], 1)
        self.assertIsNone(trial.agreement([]))


if __name__ == "__main__":
    unittest.main()
