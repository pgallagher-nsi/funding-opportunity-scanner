"""Tests for the two-rater evaluation workflow (evaluate.py): answer key, ceiling, files."""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SCANNER_SETTINGS"] = str(Path(__file__).with_name("settings_test.toml"))

import evaluate as ev  # noqa: E402
from common import write_json  # noqa: E402

S, P, L = "Strong fit", "Possible fit", "Low relevance"


class AnswerKey(unittest.TestCase):
    first = {"A": {"split": "dev", "tier": S}, "B": {"split": "test", "tier": P},
             "C": {"split": "test", "tier": L}}

    def test_settled_overrides_first_rater(self):
        key, unsettled = ev.answer_key(self.first, {"A": S, "B": L, "C": L}, {"B": L})
        self.assertEqual(key["B"]["tier"], L)
        self.assertEqual(key["B"]["split"], "test")
        self.assertEqual(unsettled, [])

    def test_unsettled_disagreement_falls_back_and_is_reported(self):
        key, unsettled = ev.answer_key(self.first, {"A": S, "B": L}, {})
        self.assertEqual(key["B"]["tier"], P)
        self.assertEqual(unsettled, ["B"])

    def test_agreement_needs_no_settling(self):
        _, unsettled = ev.answer_key(self.first, {"A": S, "B": P, "C": L}, {})
        self.assertEqual(unsettled, [])


class Ceiling(unittest.TestCase):
    def test_uses_every_shared_item_across_splits(self):
        first = {"A": {"split": "dev", "tier": S}, "B": {"split": "test", "tier": P},
                 "C": {"split": "test", "tier": L}}
        kappa, n = ev.human_ceiling(first, {"A": S, "B": P, "C": L})
        self.assertEqual(n, 3)
        self.assertAlmostEqual(kappa, 1.0)

    def test_no_second_rater(self):
        self.assertEqual(ev.human_ceiling({"A": {"split": "dev", "tier": S}}, {}), (None, 0))


def gold_listing(i):
    return {"key": f"RW-{i}", "source_type": "ReliefWeb consultancy", "title": f"Invented listing {i}",
            "url": f"https://example.org/{i}", "issuing_org": "Example Relief Agency", "countries": ["Bolivia"],
            "deadline": "2027-01-15", "text": "Invented text.", "rules_code": [], "hints": []}


@unittest.skipUnless(importlib.util.find_spec("openpyxl"), "openpyxl is not installed (evaluation only)")
class Files(unittest.TestCase):
    """Build a second-rater file, fill both raters' tiers, and reconcile, all in a temp folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = mock.patch.object(ev, "ROOT", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gold = [gold_listing(i) for i in range(1, 31)]
        write_json(ev.ROOT / "eval" / "gold_candidates.json", {"run_date": "2027-01-04", "candidates": self.gold})

    def test_second_rater_then_reconcile(self):
        from openpyxl import Workbook, load_workbook
        keys = [c["key"] for c in self.gold]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            second_path, first_path, rec_path = tmp / "second.xlsx", tmp / "first.xlsx", tmp / "rec.xlsx"

            msg = ev.cmd_second_rater(SimpleNamespace(out=str(second_path), force=False))
            self.assertTrue(msg.startswith("OK"), msg)
            # Refuses to overwrite a file that may hold labels.
            self.assertTrue(ev.cmd_second_rater(SimpleNamespace(out=str(second_path), force=False))
                            .startswith("FAIL"))

            wb = load_workbook(second_path)
            ws = wb["Labels"]
            rows = list(ws.iter_rows(min_row=2))
            self.assertEqual(sorted(r[0].value for r in rows), sorted(keys))   # all items
            self.assertNotEqual([r[0].value for r in rows], keys)              # shuffled
            for r in rows:
                r[7].value = "S"
            wb.save(second_path)

            # Fake first-rater workbook in the gold_set.xlsx layout; disagree on two items.
            wb = Workbook()
            ws = wb.active
            ws.title = "Labels"
            ws.append(["Key", "Split", "Source", "Title", "Link", "Issued by", "Countries", "Deadline",
                       "Tier", "Notes"])
            for i, k in enumerate(keys):
                ws.append([k, "dev", "", "", "", "", "", "", "L" if i < 2 else "S", None])
            wb.save(first_path)

            args = SimpleNamespace(gold=str(first_path), second=str(second_path), out=str(rec_path),
                                   force=False, allow_incomplete=False)
            msg = ev.cmd_reconcile(args)
            self.assertIn("2 disagreement", msg)

            wb = load_workbook(rec_path)
            ws = wb["Disagreements"]
            listed = [r[0].value for r in ws.iter_rows(min_row=2)]
            self.assertEqual(sorted(listed), sorted(keys[:2]))
            ws.cell(row=2, column=6, value="P")
            wb.save(rec_path)

            first = ev._read_first(first_path)
            second = ev._read_second(second_path)
            key, unsettled = ev.answer_key(first, second, ev._read_settled(rec_path))
            self.assertEqual(key[listed[0]]["tier"], P)
            self.assertEqual(unsettled, [listed[1]])

    def test_goldset_refusal_changes_nothing(self):
        write_json(ev.ROOT / "eval" / "pool.json", {"candidates": self.gold[:5]})
        (ev.ROOT / "eval" / "gold_set.xlsx").write_bytes(b"labels")
        saved = ev.ROOT / "eval" / "gold_candidates.json"
        before = saved.read_bytes()
        args = SimpleNamespace(pool=["eval/pool.json"], as_of="2027-01-04", force=False)
        self.assertTrue(ev.cmd_goldset(args).startswith("FAIL"))
        self.assertEqual(saved.read_bytes(), before)

    def test_listing_text_is_never_a_formula(self):
        from openpyxl import load_workbook
        title = '=HYPERLINK("https://example.org","Open")'
        write_json(ev.ROOT / "eval" / "pool.json", {"candidates": [dict(self.gold[0], title=title)]})
        args = SimpleNamespace(pool=["eval/pool.json"], as_of="2027-01-04", force=False)
        self.assertTrue(ev.cmd_goldset(args).startswith("OK"))
        cell = load_workbook(ev.ROOT / "eval" / "gold_set.xlsx")["Labels"]["D2"]
        self.assertEqual((cell.value, cell.data_type), (title, "s"))

    def test_reconcile_refuses_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            from openpyxl import Workbook
            wb = Workbook()
            wb.active.title = "Labels"
            wb.save(tmp / "first.xlsx")
            args = SimpleNamespace(gold=str(tmp / "first.xlsx"), second=str(tmp / "none.xlsx"),
                                   out=str(tmp / "rec.xlsx"), force=False, allow_incomplete=False)
            self.assertTrue(ev.cmd_reconcile(args).startswith("FAIL"))


if __name__ == "__main__":
    unittest.main()
