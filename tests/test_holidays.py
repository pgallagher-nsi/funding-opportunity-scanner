"""Tests for the US federal holiday calendar (holidays_us.py).

Expected dates are from the OPM federal holiday schedules for 2026 and 2027.
"""

import os
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import holidays_us  # noqa: E402


class FederalHolidays(unittest.TestCase):
    def test_2026_schedule(self):
        expected = {
            date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 5, 25),
            date(2026, 6, 19), date(2026, 7, 3),   # 4 July 2026 is a Saturday
            date(2026, 9, 7), date(2026, 10, 12), date(2026, 11, 11), date(2026, 11, 26),
            date(2026, 12, 25),
        }
        self.assertEqual(set(holidays_us.federal_holidays(2026)), expected)

    def test_2027_schedule(self):
        expected = {
            date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 5, 31),
            date(2027, 6, 18),                     # 19 June 2027 is a Saturday
            date(2027, 7, 5),                      # 4 July 2027 is a Sunday
            date(2027, 9, 6), date(2027, 10, 11), date(2027, 11, 11), date(2027, 11, 25),
            date(2027, 12, 24),                    # 25 Dec 2027 is a Saturday
            date(2027, 12, 31),                    # 1 Jan 2028 is a Saturday
        }
        self.assertEqual(set(holidays_us.federal_holidays(2027)), expected)

    def test_ordinary_day_and_name(self):
        self.assertIsNone(holidays_us.holiday_name(date(2026, 12, 1)))
        self.assertEqual(holidays_us.holiday_name(date(2026, 11, 26)), "Thanksgiving Day")


if __name__ == "__main__":
    unittest.main()
