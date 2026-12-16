"""Graph helpers: request URLs must be valid (no raw spaces), without calling Graph."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import graph  # noqa: E402


class FindItemByKeyTests(unittest.TestCase):
    def setUp(self):
        graph._list_cache.clear()
        graph._list_cache.update(site_id="site", list_id="list", web_url="https://x/Lists/L")

    def tearDown(self):
        graph._list_cache.clear()

    def _url_for(self, key, response):
        with mock.patch.object(graph, "_auth", return_value={}), \
             mock.patch.object(graph, "http_json", return_value=response) as hj:
            result = graph.find_item_by_key(key)
        return hj.call_args[0][0], result

    def test_filter_is_url_encoded(self):
        url, _ = self._url_for("RW-123", {"value": []})
        self.assertNotIn(" ", url)
        self.assertIn("$filter=fields/SourceKey%20eq%20%27RW-123%27", url)

    def test_quote_in_key_is_doubled_and_encoded(self):
        url, _ = self._url_for("GG-O'B", {"value": []})
        self.assertNotIn(" ", url)
        self.assertIn("%27GG-O%27%27B%27", url)

    def test_returns_first_id_or_none(self):
        self.assertEqual(self._url_for("RW-1", {"value": [{"id": "7"}]})[1], "7")
        self.assertIsNone(self._url_for("RW-1", {"value": []})[1])


if __name__ == "__main__":
    unittest.main()
