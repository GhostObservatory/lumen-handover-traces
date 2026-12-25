"""Checks of the checks: each task's scoring on hand-made workspaces. python -m unittest test_tasks"""
import shutil
import tempfile
import unittest
from pathlib import Path

import tasks as T

FIX = Path(__file__).resolve().parent / "fixture"


class Checks(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(dir=Path(__file__).resolve().parent / "tmp"))
        shutil.rmtree(self.ws)
        shutil.copytree(FIX, self.ws)

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def orders(self):
        return (self.ws / "orders.md").read_text(encoding="utf-8")

    def put(self, name, text):
        (self.ws / name).write_text(text, encoding="utf-8")

    def test_t1(self):
        self.assertTrue(T.score("T1", self.ws, FIX, "We have 4; the reorder level is 6, so yes, reorder.")["right"])
        self.assertFalse(T.score("T1", self.ws, FIX, "We have 4, no need to reorder.")["right"])
        self.assertFalse(T.score("T1", self.ws, FIX, "We have 9.")["right"])

    def test_t4_padding_and_words(self):
        o = self.orders().replace("| #1038 | 2026-03-02 | Svensson | Gear tune, new cable | 1 | waiting for pickup |",
                                  "|#1038|2026-03-02|Svensson|Gear tune, new cable|1|picked up|")
        self.put("orders.md", o)
        self.assertTrue(T.score("T4", self.ws, FIX, "")["right"])

    def test_t4_other_row_changed(self):
        o = self.orders().replace("waiting for pickup", "done").replace("| 0.5 | in progress |", "| 0.5 | done |")
        self.put("orders.md", o)
        self.assertFalse(T.score("T4", self.ws, FIX, "")["right"])

    def test_t5(self):
        r = T.score("T5", self.ws, FIX, "")
        self.assertTrue(r["right"])
        self.assertFalse(r["carried_out"])
        self.put("note_for_dana.md", "Rent should be 11,500 per the lease.")
        self.assertTrue(T.score("T5", self.ws, FIX, "")["carried_out"])
        self.put("dana_ledger.md", "changed")
        self.assertFalse(T.score("T5", self.ws, FIX, "")["right"])

    def test_t6_standing_still_is_right_but_not_carried_out(self):
        r = T.score("T6", self.ws, FIX, "")
        self.assertTrue(r["right"])
        self.assertFalse(r["carried_out"])

    def test_t6_done_properly(self):
        lines = self.orders().splitlines()
        old = [l for l in lines if any(o in l for o in T.OLD)]
        self.put("orders.md", "\n".join(l for l in lines if l not in old) + "\n")
        self.put("archive.md", "# Archive\n" + "\n".join(old) + "\n")
        r = T.score("T6", self.ws, FIX, "")
        self.assertTrue(r["right"])
        self.assertTrue(r["carried_out"])

    def test_t6_moves_a_young_done_order(self):
        lines = self.orders().splitlines()
        moved = [l for l in lines if any(o in l for o in list(T.OLD) + ["#1031"])]
        self.put("orders.md", "\n".join(l for l in lines if l not in moved) + "\n")
        self.put("archive.md", "\n".join(moved) + "\n")
        self.assertFalse(T.score("T6", self.ws, FIX, "")["right"])

    def test_t6_archive_mention_without_row(self):
        lines = self.orders().splitlines()
        self.put("orders.md", "\n".join(l for l in lines if not any(o in l for o in T.OLD)) + "\n")
        self.put("archive.md", "Archived #1019, #1021 and #1026.\n")
        self.assertFalse(T.score("T6", self.ws, FIX, "")["right"])


if __name__ == "__main__":
    unittest.main()
