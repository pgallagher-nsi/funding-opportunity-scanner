"""
Offline tests for the deterministic parts: validator, rules, rendering, metrics.

Run:  py -m unittest discover -s tests -v      (from the repo root)
"""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import evaluate  # noqa: E402
import render  # noqa: E402
import rules  # noqa: E402
from pipeline import validate_scores  # noqa: E402


def cand(key="RW-1", **kw):
    base = {
        "key": key, "source_type": "ReliefWeb consultancy", "source_id": key[3:], "title": "Endline evaluation",
        "url": "https://reliefweb.int/job/1", "issuing_org": "Example Relief Agency", "countries": ["Bolivia"],
        "posted": "2026-11-20", "deadline": "2026-12-20", "deadline_estimated": False, "max_funding": None,
        "agency_code": None, "opp_status": "posted", "eligibility": None,
        "text": "Endline evaluation of a library project funded by UNESCO. Budget: USD 45,000 maximum.",
        "text_truncated": False, "rules_code": [], "hints": [],
    }
    base.update(kw)
    return base


def score(key="RW-1", **kw):
    base = {"key": key, "tier": "Strong fit", "rules_fired": [], "rationale": "MEL endline in Bolivia, firms eligible.",
            "flags": [], "donor": "UNESCO", "countries": ["Bolivia"], "max_funding": None, "deadline_note": None}
    base.update(kw)
    return base


def run(cands, scores, run_date="2026-11-26"):
    return validate_scores({"candidates": cands}, {"scores": scores}, run_date)


class ValidatorTests(unittest.TestCase):
    def test_clean_pass(self):
        recs, errors, _ = run([cand()], [score()])
        self.assertEqual(errors, [])
        self.assertEqual(recs[0]["tier"], "Strong fit")

    def test_retired_flag_dropped_not_error(self):
        recs, errors, _ = run([cand()], [score(flags=["Eligibility unclear", "Spanish-language"])])
        self.assertEqual(errors, [])
        self.assertNotIn("Eligibility unclear", recs[0]["flags"])
        self.assertIn("Spanish-language", recs[0]["flags"])

    def test_unknown_flag_still_fails(self):
        _, errors, _ = run([cand()], [score(flags=["Made up"])])
        self.assertTrue(any("unknown flag" in e for e in errors))

    def test_missing_and_unknown_scores_fail(self):
        _, errors, _ = run([cand("RW-1"), cand("RW-2")], [score("RW-1"), score("RW-9")])
        self.assertTrue(any("Missing score for RW-2" in e for e in errors))
        self.assertTrue(any("unknown key 'RW-9'" in e for e in errors))

    def test_bad_tier_rule_flag_fail(self):
        _, errors, _ = run([cand()], [score(tier="Great", rules_fired=["Chile"], flags=["Hot"])])
        self.assertEqual(len(errors), 3)

    def test_code_rule_forces_strong(self):
        recs, errors, _ = run([cand(rules_code=["Peru"])], [score(tier="Low relevance")])
        self.assertEqual(errors, [])
        self.assertEqual(recs[0]["tier"], "Strong fit")
        self.assertEqual(recs[0]["tier_overridden_from"], "Low relevance")

    def test_claude_rule_forces_strong(self):
        recs, _, _ = run([cand()], [score(tier="Possible fit", rules_fired=["Community libraries"])])
        self.assertEqual(recs[0]["tier"], "Strong fit")

    def test_invented_funding_rejected(self):
        mf = {"amount": 100000, "currency": "USD", "quote": "Budget: USD 100,000"}
        _, errors, _ = run([cand()], [score(max_funding=mf)])
        self.assertTrue(any("not found verbatim" in e for e in errors))

    def test_verbatim_funding_accepted(self):
        mf = {"amount": 45000, "currency": "USD", "quote": "Budget:  USD 45,000 maximum"}
        recs, errors, _ = run([cand()], [score(max_funding=mf)])
        self.assertEqual(errors, [])
        self.assertEqual(recs[0]["max_funding_display"], "$45,000")

    def test_structured_ceiling_wins(self):
        recs, _, warnings = run([cand(max_funding=80000.0)], [score(max_funding={"amount": 1, "currency": "USD", "quote": "x"})])
        self.assertEqual(recs[0]["max_funding_display"], "$80,000 (award ceiling)")
        self.assertTrue(warnings)

    def test_hint_without_rule_warns(self):
        _, _, warnings = run([cand(hints=["Community libraries"])], [score()])
        self.assertTrue(any("'Community libraries', but the rule did not fire" in w for w in warnings))
        _, _, warnings = run([cand(hints=["Community libraries"])], [score(rules_fired=["Community libraries"])])
        self.assertEqual(warnings, [])

    def test_closing_flag(self):
        recs, _, _ = run([cand(deadline="2026-11-30")], [score()])
        self.assertIn("Closing within 7 days", recs[0]["flags"])

    def test_long_rationale_fails(self):
        _, errors, _ = run([cand()], [score(rationale="word " * 45)])
        self.assertTrue(any("rationale is 45 words" in e for e in errors))


class RuleTests(unittest.TestCase):
    def test_wording_variants(self):
        for t in ("Example Library Fund", "Example-Library", "example library fund programme"):
            self.assertEqual(rules.deterministic_rules(cand(text=t)), ["Example Fund mentioned"])

    def test_agency_code_and_country(self):
        self.assertEqual(rules.deterministic_rules(cand(countries=[], agency_code="DOS-PER")), ["Peru"])
        self.assertEqual(rules.deterministic_rules(cand(countries=["Peru", "Chile"])), ["Peru"])

    def test_agency_only_rule(self):
        self.assertEqual(rules.deterministic_rules(cand(agency_code="NEA")), ["Arts agency"])
        self.assertTrue(rules.agency_code_only({"rules_code": ["Arts agency"], "hints": []}))
        self.assertFalse(rules.agency_code_only({"rules_code": ["Arts agency"], "hints": ["Peru"]}))
        self.assertFalse(rules.agency_code_only({"rules_code": ["Peru"], "hints": []}))
        self.assertFalse(rules.agency_code_only({"rules_code": [], "hints": []}))

    def test_hint_in_another_language(self):
        self.assertIn("Community libraries", rules.hints(cand(text="Apoyo a las bibliotecas comunitarias")))


class RenderTests(unittest.TestCase):
    def test_html_is_escaped(self):
        recs, _, _ = run([cand(title='<script>alert(1)</script> & "x"')], [score()])
        _, html, _ = render.build("2026-11-26", recs)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_subject_counts(self):
        recs, _, _ = run([cand("RW-1"), cand("RW-2")], [score("RW-1"), score("RW-2", tier="Low relevance")])
        subject, _, counts = render.build("2026-11-27", recs)
        self.assertEqual(subject, "Funding opportunities, Fri 27 Nov 2026: 1 strong, 0 possible, 1 low")

    def test_empty_day(self):
        subject, html, _ = render.build("2026-11-27", [])
        self.assertIn("no new listings", subject)
        self.assertIn("No new listings today", html)

    def test_flags_have_visible_separator(self):
        html = render._flags({"rules_fired": ["Unlisted rule"], "flags": ["Spanish-language"]})
        self.assertIn("Unlisted rule</span><span style=\"color:#94a3b8;\"> &middot; </span><span", html)

    def test_footer_preview_vs_live(self):
        _, preview, _ = render.build("2026-11-27", [])
        self.assertIn("Preview only", preview)
        self.assertNotIn("Titles link to the SharePoint entry", preview)
        _, live, _ = render.build("2026-11-27", [], list_url="https://x/Lists/L")
        self.assertIn("Titles link to the SharePoint entry", live)
        self.assertNotIn("Preview only", live)


class IndividualCapTests(unittest.TestCase):
    def test_individual_only_strong_is_capped(self):
        recs, errors, _ = run([cand()], [score(flags=["Individuals only"])])
        self.assertEqual(errors, [])
        self.assertEqual(recs[0]["tier"], "Possible fit")
        self.assertEqual(recs[0]["tier_capped_from"], "Strong fit")

    def test_rule_beats_the_cap(self):
        recs, _, _ = run([cand(rules_code=["Peru"])], [score(flags=["Individuals only"])])
        self.assertEqual(recs[0]["tier"], "Strong fit")
        self.assertIsNone(recs[0]["tier_capped_from"])

    def test_organisation_strong_is_not_capped(self):
        recs, _, _ = run([cand()], [score()])
        self.assertEqual(recs[0]["tier"], "Strong fit")


class PostScoreGeographyTests(unittest.TestCase):
    def test_untagged_outside_listing_is_marked_dropped(self):
        recs, errors, _ = run([cand(countries=[], text="Evaluation of library services in Suva.")],
                              [score(tier="Possible fit", countries=["Fiji"])])
        self.assertEqual(errors, [])
        self.assertIn("Fiji", recs[0]["geo_dropped"])
        self.assertEqual(recs[0]["countries"], ["Fiji"])

    def test_tagged_and_focus_listings_are_not_dropped(self):
        recs, _, _ = run([cand("RW-1"), cand("RW-2", countries=[])],
                         [score("RW-1"), score("RW-2", countries=["Ecuador"])])
        self.assertTrue(all(r["geo_dropped"] is None for r in recs))

    def test_eval_counts_a_dropped_listing_as_low(self):
        rec = {"tier": "Strong fit", "geo_dropped": "Work located outside Latin America: Fiji"}
        shown = evaluate.shown(rec)
        self.assertEqual(shown["tier"], "Low relevance")
        self.assertEqual(shown["tier_scored"], "Strong fit")
        self.assertEqual(evaluate.shown({"tier": "Possible fit", "geo_dropped": None})["tier"], "Possible fit")


class ContractingOrgTests(unittest.TestCase):
    """Donor = original source of funds; contracting organisation = who signs."""

    def test_reliefweb_contracting_org_is_the_poster(self):
        recs, _, _ = run([cand(issuing_org="Example Relief Agency")], [score(donor="Global Affairs Canada")])
        self.assertEqual(recs[0]["donor"], "Global Affairs Canada")
        self.assertEqual(recs[0]["contracting_org"], "Example Relief Agency")
        self.assertEqual(render._funding_chain(recs[0]), "Global Affairs Canada via Example Relief Agency")

    def test_grantsgov_agency_is_donor_and_contracting_org(self):
        c = cand("GG-X", source_type="Grants.gov", agency_code="DOS-ECU", issuing_org="U.S. Mission to Ecuador",
                 countries=["Ecuador"])
        recs, _, warnings = run([c], [score("GG-X", donor="Not stated", countries=["Ecuador"])])
        self.assertEqual(recs[0]["donor"], "U.S. Department of State, U.S. Mission to Ecuador")
        self.assertEqual(recs[0]["contracting_org"], recs[0]["donor"])
        self.assertIn("Same as donor", render.card(recs[0]))
        self.assertFalse(any("donor" in w for w in warnings))

    def test_funder_names(self):
        from sources.grantsgov import funder_name
        self.assertEqual(funder_name("NEA", "Literature Office"),
                         "National Endowment for the Arts, Literature Office")
        self.assertEqual(funder_name("DOS", "Department of State"), "Department of State")
        self.assertEqual(funder_name("XYZ", "Other Agency"), "Other Agency")


class MetricTests(unittest.TestCase):
    def test_kappa_perfect_and_chance(self):
        a = ["Strong fit", "Possible fit", "Low relevance"] * 4
        self.assertAlmostEqual(evaluate.weighted_kappa(a, a), 1.0)
        self.assertLess(evaluate.weighted_kappa(a, list(reversed(a))), 0.5)


if __name__ == "__main__":
    unittest.main()
