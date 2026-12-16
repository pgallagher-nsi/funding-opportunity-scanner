"""Donor check: translations and acronyms count as found; invented donors still warn."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import donors  # noqa: E402

FR = "Étude à Genève, financée par la Banque asiatique de développement."
EU = "The consortium is implementing the EU Support for Example Libraries project."


class DonorCheckTests(unittest.TestCase):
    def test_translation_found(self):
        self.assertTrue(donors.found("Asian Development Bank", FR))
        self.assertTrue(donors.found("Asian Development Bank (ADB)", FR))

    def test_acronym_found(self):
        self.assertTrue(donors.found("European Union", EU))

    def test_plain_word_match_still_works(self):
        self.assertTrue(donors.found("Global Affairs Canada", "Funded by Global Affairs Canada."))
        self.assertTrue(donors.found("German Federal Ministry (BMZ)", "on behalf of BMZ"))

    def test_invented_donor_still_flagged(self):
        self.assertFalse(donors.found("Japan International Cooperation Agency", FR))
        self.assertFalse(donors.found("UNICEF", FR))
        self.assertFalse(donors.found("Gates Foundation", EU))

    def test_extra_names_from_settings(self):
        self.assertTrue(donors.found("Example Library Fund", "Financiado por el Fondo Ejemplo de Bibliotecas"))
        self.assertTrue(donors.found("ELF", "supported by the Example Library Fund"))

    def test_lowercase_word_is_not_an_acronym(self):
        self.assertFalse(donors.found("European Union", "see eu.example for details"))


if __name__ == "__main__":
    unittest.main()
