import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "edit"))

import charvis
import pro_fx


class TestStrictPass(unittest.TestCase):
    def test_two_of_three_pass(self):
        self.assertTrue(charvis.strict_pass([0.10, 0.09, -0.05], 0.08))
        self.assertTrue(charvis.strict_pass([0.10, None, 0.09], 0.08))

    def test_one_of_three_fails(self):
        self.assertFalse(charvis.strict_pass([0.10, -0.10, -0.10], 0.08))
        self.assertFalse(charvis.strict_pass([0.10, None, None], 0.08))

    def test_unreadable_frames_never_pass(self):
        self.assertFalse(charvis.strict_pass([None, None, None], 0.08))
        self.assertFalse(charvis.strict_pass([], 0.08))

    def test_margin_is_inclusive(self):
        self.assertTrue(charvis.strict_pass([0.08, 0.08, 0.0], 0.08))


class TestPresentGrouped(unittest.TestCase):
    def _scorer_with_rels(self, rels):
        sc = charvis.Scorer.__new__(charvis.Scorer)
        sc.score = lambda items: [None if r is None else {"rel": r} for r in rels]
        return sc

    def test_grouped_verdicts(self):
        sc = self._scorer_with_rels([0.10, 0.09, -0.05, 0.10, -0.1, -0.1, None, 0.2, 0.2])
        self.assertEqual(sc.present_grouped([1] * 9, margin=0.08), [True, False, True])


class TestFaceCenterChoice(unittest.TestCase):
    def test_picks_clear_winner(self):
        self.assertEqual(charvis.pick_face_center([(0.9, 0.30), (0.70, 0.60)]), 0.30)

    def test_ambiguous_tie_returns_none(self):
        self.assertIsNone(charvis.pick_face_center([(0.90, 0.30), (0.89, 0.60)]))

    def test_single_face_and_empty(self):
        self.assertEqual(charvis.pick_face_center([(0.5, 0.42)]), 0.42)
        self.assertIsNone(charvis.pick_face_center([]))

    def test_clamp_cx(self):
        self.assertEqual(charvis.clamp_cx(0.02), 0.15)
        self.assertEqual(charvis.clamp_cx(0.5), 0.5)
        self.assertEqual(charvis.clamp_cx(0.97), 0.85)


class TestStripResetFx(unittest.TestCase):
    def test_removes_zoom_reset_effects(self):
        fx = ["flash", "punch", "zoom_in", "pulse", "whip_in", "shake", "drift"]
        self.assertEqual(pro_fx.strip_reset_fx(fx), ["flash", "drift"])

    def test_keeps_other_effects_and_order(self):
        self.assertEqual(pro_fx.strip_reset_fx(["drift", "glitch", "ramp"]), ["drift", "glitch", "ramp"])
        self.assertEqual(pro_fx.strip_reset_fx([]), [])


if __name__ == "__main__":
    unittest.main()
