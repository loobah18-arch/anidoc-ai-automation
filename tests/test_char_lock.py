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


class TestStrictPassN(unittest.TestCase):
    def test_four_of_five_passes(self):
        self.assertTrue(charvis.strict_pass_n([0.1, 0.09, 0.12, -0.05, 0.1], 0.08, 4, 4))

    def test_three_of_five_fails(self):
        self.assertFalse(charvis.strict_pass_n([0.1, 0.09, -0.05, -0.05, 0.1], 0.08, 4, 4))

    def test_unreadable_counts_against_readable_minimum(self):
        self.assertTrue(charvis.strict_pass_n([0.1, 0.09, 0.12, 0.1, None], 0.08, 4, 4))
        self.assertFalse(charvis.strict_pass_n([0.1, 0.09, 0.12, None, None], 0.08, 4, 4))


class TestSpeakerConfidentOther(unittest.TestCase):
    def test_confident_other_rejects(self):
        self.assertTrue(charvis.speaker_is_confident_other({"Megumi Fushiguro": 12, "Satoru Gojo": 2}, "Megumi Fushiguro", "Satoru Gojo"))

    def test_weak_votes_keep_segment(self):
        self.assertFalse(charvis.speaker_is_confident_other({"Megumi Fushiguro": 3, "Satoru Gojo": 0}, "Megumi Fushiguro", "Satoru Gojo"))
        self.assertFalse(charvis.speaker_is_confident_other({"Megumi Fushiguro": 5, "Satoru Gojo": 4}, "Megumi Fushiguro", "Satoru Gojo"))

    def test_topic_or_unidentified_never_confident_other(self):
        self.assertFalse(charvis.speaker_is_confident_other({"Satoru Gojo": 9}, "Satoru Gojo", "Satoru Gojo"))
        self.assertFalse(charvis.speaker_is_confident_other({}, None, "Satoru Gojo"))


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


class TestTemplatePairs(unittest.TestCase):
    def test_slash_tear_slam_pairs(self):
        out = pro_fx.pair_transitions(4, ["slash", "tear", "slam"])
        self.assertEqual(out[0], ["slash_out"])
        self.assertEqual(out[1], ["slash_in"])
        self.assertEqual(out[2], ["tear_in"])
        for f_ in ("flash", "punch", "burst", "border", "slam"):
            self.assertIn(f_, out[3])


class TestTemplateFilters(unittest.TestCase):
    def test_new_fx_build_filters(self):
        vf = pro_fx.build_shot_fx(1.0, 1080, 1300, ["slash_in", "spin_in", "tear_in", "burst", "border", "freeze", "slam"],
                                  cx=0.4, accent="33D6FF", stamp_text="Gojo", stamp_font="/fonts/Montserrat-ExtraBold.otf")
        for needle in ("rotate=", "rgbashift=rh=-22", "gblur=sigma=14:enable='lt(t\\,0.10)'", "drawbox=", "loop=loop=1", "drawtext="):
            self.assertIn(needle, vf)
        self.assertIn("0x33D6FF@0.9", vf)
        self.assertIn("text='Gojo'", vf)

    def test_no_stamp_without_font(self):
        vf = pro_fx.build_shot_fx(1.0, 1080, 1300, ["slam"], stamp_text="Gojo", stamp_font="")
        self.assertNotIn("drawtext=", vf)


if __name__ == "__main__":
    unittest.main()
