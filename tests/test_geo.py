"""Tests for the geography pre-filter (geo.py)."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import geo  # noqa: E402


def rw(countries, title="Consultancy", text="", iso3=None):
    return {"key": "RW-1", "source_type": "ReliefWeb consultancy", "title": title, "text": text,
            "countries": countries, "country_iso3": iso3}


def dos(code, issuer, title="Small grants", text=""):
    return {"key": "GG-1", "source_type": "Grants.gov", "title": title, "text": text,
            "countries": [], "agency_code": code, "issuing_org": issuer}


class IssuerCountry(unittest.TestCase):
    def test_mission_to_country(self):
        self.assertEqual(geo.issuer_country("U.S. Mission to Dominican Republic", "DOS-DOM"),
                         "Dominican Republic")

    def test_cote_divoire_spelling_fixed(self):
        self.assertEqual(geo.issuer_country("U.S. Mission to Cote d Ivoire", "DOS-CIV"), "Côte d'Ivoire")

    def test_embassy_in_city_country(self):
        self.assertEqual(geo.issuer_country("U.S. Embassy Quito, Ecuador", "DOS-ECU"), "Ecuador")

    def test_bureau_has_no_country(self):
        self.assertIsNone(geo.issuer_country("Bureau Of Educational and Cultural Affairs", "DOS-ECA"))

    def test_mission_to_international_body(self):
        self.assertIsNone(geo.issuer_country("U.S. Mission to the European Union", "DOS-USA"))
        self.assertIsNone(geo.issuer_country("U.S. Mission to International Organizations in Vienna",
                                             "DOS-UNVIE"))

    def test_other_agency_has_no_country(self):
        self.assertIsNone(geo.issuer_country("National Endowment for the Arts", "NEA"))

    def test_leading_the_is_dropped(self):
        self.assertEqual(geo.issuer_country("U.S. Mission to the Philippines", "DOS-PHL"), "Philippines")
        self.assertEqual(geo.issuer_country("U.S. Mission to the Republic of the Marshall Islands", "DOS-MHL"),
                         "Republic of the Marshall Islands")

    def test_nonstandard_code(self):
        self.assertEqual(geo.issuer_country("U.S. Mission to Honduras", "DOS-HDS"), "Honduras")


class ReliefWebFilter(unittest.TestCase):
    def test_outside_only_is_dropped(self):
        self.assertIsNotNone(geo.exclusion_reason(rw(["Philippines", "Thailand"])))

    def test_multi_country_with_one_focus_country_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(rw(["Jordan", "Ecuador"])))

    def test_no_country_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(rw([])))

    def test_neighbouring_countries_are_dropped(self):
        self.assertIsNotNone(geo.exclusion_reason(rw(["Canada", "Suriname"])))

    def test_united_states_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(rw(["United States of America"])))

    def test_reliefweb_country_names_are_recognised(self):
        for name in ["Bolivia (Plurinational State of)", "Dominican Republic", "El Salvador", "Haïti", "Costa Rica",
                     "Brasil", "México", "United States of America"]:
            self.assertIsNone(geo.exclusion_reason(rw([name])), name)

    def test_iso3_rescues_unknown_spelling(self):
        self.assertIsNone(geo.exclusion_reason(rw(["Some New Spelling"], iso3=["BOL"])))

    def test_ignored_phrase_is_not_the_country(self):
        self.assertIsNotNone(geo.exclusion_reason(rw(["Canada"], title="New Mexico and Ontario survey")))
        self.assertIsNone(geo.exclusion_reason(rw(["Canada"], title="New Mexico and Mexico survey")))

    def test_country_after_the_word_new_is_recognised(self):
        self.assertTrue(geo.names_focus("New Peru education project"))

    def test_ignored_phrase_only_matches_from_the_start_of_a_word(self):
        self.assertEqual(geo._clean("Outer North America, XNorth America"), "Outer  , XNorth America")

    def test_longer_word_is_not_the_country(self):
        self.assertFalse(geo.names_focus("Chilean wine, Peruvian music and Panama-style hats"))

    def test_focus_country_in_title_rescues_a_wrong_tag(self):
        self.assertIsNone(geo.exclusion_reason(rw(["Kenya"], title="Evaluation in Colombia")))

    def test_rule_hint_overrides_geography(self):
        c = rw(["Philippines"], text="Experience in Peru required")
        self.assertIsNone(geo.exclusion_reason(c))

    def test_hint_wording_overrides_geography(self):
        self.assertIsNone(geo.exclusion_reason(rw(["Nepal"], title="Community library evaluation")))


class PostScoreDrop(unittest.TestCase):
    """Untagged ReliefWeb listings, judged on the countries Claude read from the text."""

    def test_untagged_outside_is_dropped(self):
        self.assertIsNotNone(geo.post_score_reason(rw([]), ["Syria"]))
        self.assertIsNotNone(geo.post_score_reason(rw([]), ["Jordan", "Solomon Islands"]))

    def test_untagged_with_one_focus_country_is_kept(self):
        self.assertIsNone(geo.post_score_reason(rw([]), ["Lebanon", "Guatemala"]))

    def test_no_extracted_country_is_kept(self):
        self.assertIsNone(geo.post_score_reason(rw([]), []))

    def test_global_remote_or_region_wording_is_kept(self):
        for names in (["Global"], ["Remote"], ["Multiple countries"], ["South America"], ["United States"],
                      ["Syria", "Home-based"]):
            self.assertIsNone(geo.post_score_reason(rw([]), names), names)

    def test_ignored_region_is_dropped(self):
        self.assertIsNotNone(geo.post_score_reason(rw([]), ["North America"]))

    def test_tagged_listing_is_left_to_prefilter(self):
        self.assertIsNone(geo.post_score_reason(rw(["Syria"]), ["Syria"]))

    def test_rule_fired_is_kept(self):
        self.assertIsNone(geo.post_score_reason(rw([]), ["Nepal"], rules_fired=["Community libraries"]))
        self.assertIsNone(geo.post_score_reason(rw([], title="Community library evaluation"), ["Nepal"]))

    def test_grants_gov_is_not_affected(self):
        self.assertIsNone(geo.post_score_reason(dos("DOS-DRL", "Bureau of DRL"), ["Ukraine"]))


class StateDepartmentFilter(unittest.TestCase):
    def test_outside_embassy_is_dropped(self):
        self.assertIsNotNone(geo.exclusion_reason(dos("DOS-IDN", "U.S. Mission to Indonesia")))

    def test_focus_embassy_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(dos("DOS-ECU", "U.S. Mission to Ecuador")))

    def test_nonstandard_code_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(dos("DOS-HDS", "U.S. Embassy Tegucigalpa")))

    def test_unknown_code_with_focus_issuer_name_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(dos("DOS-XYZ", "U.S. Mission to the Dominican Republic")))

    def test_neighbouring_embassy_is_dropped(self):
        self.assertIsNotNone(geo.exclusion_reason(dos("DOS-CAN", "U.S. Mission to Canada")))

    def test_bureau_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(dos("DOS-DRL", "Bureau of Democracy Human Rights and Labor")))

    def test_multilateral_mission_is_kept(self):
        self.assertIsNone(geo.exclusion_reason(dos("DOS-UNVIE", "U.S. Mission to the International Organizations")))

    def test_embassy_naming_a_focus_country_in_text_is_kept(self):
        c = dos("DOS-FRA", "U.S. Mission to France", text="Programme with partners in Chile and Uruguay")
        self.assertIsNone(geo.exclusion_reason(c))

    def test_other_agencies_always_kept(self):
        c = {"key": "GG-2", "source_type": "Grants.gov", "title": "Research grants", "text": "",
             "countries": [], "agency_code": "XYZ", "issuing_org": "Some Other Agency"}
        self.assertIsNone(geo.exclusion_reason(c))

    def test_split_separates_and_labels(self):
        kept, excluded = geo.split([rw(["Ecuador"]), rw(["Fiji"])])
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(excluded), 1)
        self.assertIn("Fiji", excluded[0]["exclusion_reason"])


class FilterOff(unittest.TestCase):
    def test_nothing_is_dropped(self):
        with mock.patch.object(geo, "ENABLED", False):
            self.assertIsNone(geo.exclusion_reason(rw(["Fiji"])))
            self.assertIsNone(geo.exclusion_reason(dos("DOS-IDN", "U.S. Mission to Indonesia")))
            self.assertIsNone(geo.post_score_reason(rw([]), ["Fiji"]))


if __name__ == "__main__":
    unittest.main()
