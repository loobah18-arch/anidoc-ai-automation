import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "edit"))

import meta_utils as mu
import action_check
import edit.gate as gate


class TestEditQualityV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lore_all = json.loads((ROOT / "edit" / "lore.json").read_text(encoding="utf-8"))
        cls.ds_lore = lore_all["demon-slayer-kimetsu-no-yaiba"]
        cls.jjk_lore = lore_all["jujutsu-kaisen"]
        cls.ds_known = mu.canonical_known_names(
            cls.ds_lore,
            {"Sabito": ["sabito"], "Tanjuro Kamado": ["tanjuro", "kamado"]},
        )
        cls.jjk_known = mu.canonical_known_names(
            cls.jjk_lore,
            {"Sukuna": ["sukuna"], "Satoru Gojou": ["gojou", "satoru"]},
        )

    def test_vocative_detection_matches_direct_address_only(self):
        # Spoken TO (vocatives)
        self.assertIn("Yuta Okkotsu", mu.detect_vocatives("Okkotsu, I need your help.", self.jjk_known))
        self.assertIn("Tanjiro Kamado", mu.detect_vocatives("Hold on, Tanjiro!", self.ds_known))
        self.assertIn("Giyu Tomioka", mu.detect_vocatives("Hey Giyu-san, listen to me.", self.ds_known))
        self.assertIn("Tanjiro Kamado", mu.detect_vocatives("Tanjiro!", self.ds_known))

        # Only talked ABOUT (must NOT qualify as vocative)
        talk_s5e02 = [
            "I thought that it would have been better if I had died instead of Rengoku-san.",
            "I thought that Rengoku-san could have defeated Muzan someday.",
            "But what should I tell Giyu-san?",
        ]
        self.assertEqual(mu.detect_vocatives(talk_s5e02, self.ds_known), [])

        talk_s3e02_about = [
            "Sukuna is plotting something that uses Fushiguro.",
            "If Sukuna appears and takes control of me again, I need you to kill me.",
            "Can Yuta stop a Sukuna\u2011possessed host?",
        ]
        self.assertEqual(mu.detect_vocatives(talk_s3e02_about, self.jjk_known), [])

    def test_presence_rule_vocative_and_identify_share(self):
        # Run 84 style: Okkotsu spoken TO, Sukuna only talked about and <15% identify()
        talk_84 = [
            "Okkotsu, I need your help.",
            "Sukuna is plotting something that uses Fushiguro.",
            "Can I trust you to do that for me?",
        ]
        ident_84 = {
            "frames": 39,
            "votes": {"Jogo": 19, "Yuta Okkotsu": 11, "Nobara Kugisaki": 4, "Ryomen Sukuna": 1},
        }
        trust_84 = lambda nm, clear: nm == "Yuta Okkotsu"
        present_84 = mu.present_characters(talk_84, ident_84, self.jjk_known, present_share=0.15, ep_trust_fn=trust_84)
        self.assertEqual(present_84, ["Yuta Okkotsu"])

        # Run 105 style: Rengoku/Muzan talked about, Giyu at 17.9% trusted, Inosuke/Nezuko/Muichiro untrusted
        talk_105 = [
            "I thought that it would have been better if I had died instead of Rengoku-san.",
            "I thought that Rengoku-san could have defeated Muzan someday.",
            "But what should I tell Giyu-san?",
        ]
        ident_105 = {
            "frames": 28,
            "votes": {"Inosuke Hashibira": 9, "Nezuko Kamado": 8, "Muichiro Tokito": 5, "Giyu Tomioka": 5},
        }
        trust_105 = lambda nm, clear: nm == "Giyu Tomioka"
        present_105 = mu.present_characters(talk_105, ident_105, self.ds_known, present_share=0.15, ep_trust_fn=trust_105)
        self.assertEqual(present_105, ["Giyu Tomioka"])

        # Nobody qualifies -> empty list (triggers generic title/question)
        ident_empty = {"frames": 28, "votes": {"Rui": 2}}
        present_none = mu.present_characters(talk_105, ident_empty, self.ds_known, present_share=0.15)
        self.assertEqual(present_none, [])

    def test_display_name_prefers_said_alias_then_lore_short(self):
        self.assertEqual(
            mu.display_name("Yuta Okkotsu", "Okkotsu, I need your help.", self.jjk_lore, self.jjk_known),
            "Okkotsu",
        )
        self.assertEqual(
            mu.display_name("Yuta Okkotsu", "I need your help.", self.jjk_lore, self.jjk_known),
            "Yuta",
        )
        self.assertEqual(
            mu.display_name("Kyojuro Rengoku", "", self.ds_lore, self.ds_known),
            "Rengoku",
        )
        self.assertEqual(
            mu.display_name("Ryomen Sukuna", "", self.jjk_lore, self.jjk_known),
            "Sukuna",
        )
        self.assertEqual(
            mu.display_name("Satoru Gojo", "", self.jjk_lore, self.jjk_known),
            "Gojo",
        )
        self.assertEqual(
            mu.display_name("Giyu Tomioka", "What should I tell Giyu-san?", self.ds_lore, self.ds_known),
            "Giyu",
        )

    def test_description_builder_whole_sentences_single_spaces_max_220(self):
        talk = (
            "Okkotsu, I need your help. "
            "Sukuna is plotting something that uses Fushiguro. "
            "He was able to take over my body in Shibuya after I was forced to eat ten fingers at once. "
            "There's now a total of fifteen fingers inside of me. "
            "Even if I am fed the remaining five all at once, I do not think he can take over."
        )
        desc = mu.build_description(talk, max_chars=220)
        body, tags_line = desc.split("\n\n", 1)
        self.assertLessEqual(len(body), 220)
        self.assertNotIn("\n", body)
        self.assertNotIn("  ", body)
        self.assertIn(body[-1], ".!?")
        # Must NOT chop mid-sentence like "...after I was forced to"
        self.assertTrue(body.endswith("inside of me."))
        self.assertEqual(tags_line, "#animeedit #anime #phonk #shorts")

    def test_caption_clamping_with_overlapping_word_times(self):
        # Simulate Whisper translation stretching word times of line 0 past line 1's start.
        lines = [
            [
                {"w": "But", "s": 10.0, "e": 10.6},
                {"w": "if", "s": 10.6, "e": 11.4},
                {"w": "he", "s": 11.8, "e": 12.6},     # overlaps into line 1!
                {"w": "does", "s": 12.6, "e": 13.5},   # overlaps well past line 1!
            ],
            [
                {"w": "able", "s": 11.5, "e": 12.0},
                {"w": "to", "s": 12.0, "e": 12.4},
                {"w": "take", "s": 12.4, "e": 12.9},
                {"w": "over", "s": 12.9, "e": 13.3},
            ],
        ]
        clamped = mu.clamp_caption_lines_and_words(
            lines,
            to_out_fn=lambda t: t - 10.0,
            piece_end_out_fn=lambda t: 5.0,
            total_conv=5.0,
            hook=0.0,
        )
        self.assertEqual(len(clamped), 2)
        l0, l1 = clamped[0], clamped[1]
        # Line 1 must start at or after Line 0 ends (zero overlap).
        self.assertGreaterEqual(l1["start"], l0["end"])
        for ln in clamped:
            for a, b in ln["spans"]:
                self.assertGreaterEqual(a, ln["start"])
                self.assertLessEqual(b, ln["end"])
                self.assertGreater(b, a)
            for (_, b_prev), (a_next, _) in zip(ln["spans"], ln["spans"][1:]):
                self.assertLessEqual(b_prev, a_next)

    def test_fuzzy_cast_name_fix(self):
        fixed = mu.correct_cast_names("But what should I tell Gyuu-san?", self.ds_known, self.ds_lore)
        self.assertEqual(fixed, "But what should I tell Giyu-san?")

        fixed_uni = mu.correct_cast_names("Can Tanjirou and Inoske save Gyuu\u2011san?", self.ds_known, self.ds_lore)
        self.assertEqual(fixed_uni, "Can Tanjiro and Inosuke save Giyu-san?")

        # Must preserve exact known cast name Tanjuro, series ranks (Hashira), and common English words (ruin, making)
        safe = mu.correct_cast_names("Tanjuro stopped making ruin of Hashira in battle.", self.ds_known, self.ds_lore)
        self.assertEqual(safe, "Tanjuro stopped making ruin of Hashira in battle.")

    def test_speaker_smoothing_and_short_fragment_merge(self):
        # Two sentences separated by 0.5s (< 1.0s) cannot flip speaker mid-exchange.
        sents = [
            [{"w": "Yes.", "s": 1.0, "e": 1.4}, {"w": "That's", "s": 1.4, "e": 1.8}, {"w": "right.", "s": 1.8, "e": 2.2}],
            [{"w": "But", "s": 2.7, "e": 3.0}, {"w": "why?", "s": 3.0, "e": 3.4}],
            [{"w": "Wait", "s": 5.0, "e": 5.4}, {"w": "for", "s": 5.4, "e": 5.7}, {"w": "me", "s": 5.7, "e": 6.0}, {"w": "here.", "s": 6.0, "e": 6.5}],
        ]
        sm = mu.smooth_speaker_turns(sents, [0, 1, 1], min_gap_sec=1.0)
        # Sentence 1 is only 0.5s after Sentence 0 -> smoothed to speaker 0; Sentence 2 is 1.6s later -> speaker 1
        self.assertEqual(sm, [0, 0, 1])

        lines, spk = mu.split_and_merge_lines(sents, [0, 0, 1], max_words=5, min_words=3)
        # "But why?" (< 3 words) merges into previous same-speaker line
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(lines[0]), 5)
        self.assertEqual(spk, [0, 1])

    def test_question_and_title_validation_and_face_placement(self):
        # Unicode dash + off-screen name must be rejected
        ok, why = mu.validate_question("Can Yuta kill Sukuna\u2011possessed host?", ["Yuta Okkotsu"], self.jjk_known)
        self.assertFalse(ok)
        # Versus with single on-screen character must be rejected
        ok2, _ = mu.validate_question("Who wins: Yuta or Sukuna?", ["Yuta Okkotsu"], self.jjk_known)
        self.assertFalse(ok2)
        # Good 6-word scene question passes
        ok3, why3 = mu.validate_question("Why did Yuji ask Yuta that?", ["Yuji Itadori", "Yuta Okkotsu"], self.jjk_known)
        self.assertTrue(ok3, why3)

        # Title claiming who said a line or naming off-screen character fails
        tok1, _, _ = mu.validate_title("Rengoku goes all out 🔥", ["Giyu Tomioka"], self.ds_known)
        self.assertFalse(tok1)
        tok2, _, _ = mu.validate_title("Giyu says it is over 🔥", ["Giyu Tomioka"], self.ds_known)
        self.assertFalse(tok2)
        tok3, _, _ = mu.validate_title("Giyu never forgot that promise 🥶", ["Giyu Tomioka"], self.ds_known)
        self.assertTrue(tok3)

        # Caption Y avoids face box at mid-frame
        y = mu.choose_caption_y(1300, cap_h=200, face_box=(340, 450, 400, 400))
        self.assertGreaterEqual(y - 100, 450 + 400 + 16)
        self.assertLessEqual(y + 100, int(1300 * 0.90))

    def test_build_tags_and_fallback_title(self):
        tags = mu.build_tags(
            "demon-slayer-kimetsu-no-yaiba",
            ["Giyu Tomioka", "Tanjiro Kamado"],
            lore_series=self.ds_lore,
            series_short="demonslayer",
        )
        self.assertEqual(
            tags,
            ["demonslayer", "giyu", "tanjiro", "animeedit", "anime", "phonk", "amv", "shorts"],
        )
        t_calm = mu.fallback_title(["Giyu"], talk_is_fight=False)
        self.assertNotIn("goes all out", t_calm)
        self.assertNotIn("battle IQ", t_calm)

    def test_gate_fight_holds_names_meta_credits_and_captions(self):
        # c_fight: >= 70% act >= 0.025 and 0 cards
        good_plan = {
            "tempo": 120.0,
            "plan": [
                {"beats": [17, 18], "ep": "jujutsu-kaisen:S3E02", "start": 430.0, "dur": 0.5, "act": 0.05, "ep_act_p70": 0.02, "ep_act_p80": 0.03, "card": False},
                {"beats": [18, 20], "ep": "jujutsu-kaisen:S3E02", "start": 440.0, "dur": 1.0, "act": 0.04, "ep_act_p70": 0.02, "ep_act_p80": 0.03, "card": False},
                {"beats": [20, 22], "ep": "jujutsu-kaisen:S3E02", "start": 450.0, "dur": 1.0, "act": 0.03, "ep_act_p70": 0.02, "ep_act_p80": 0.03, "card": False},
                {"beats": [22, 26], "ep": "jujutsu-kaisen:S3E02", "start": 460.0, "dur": 2.0, "act": 0.06, "ep_act_p70": 0.02, "ep_act_p80": 0.03, "card": False},
            ],
        }
        self.assertEqual(gate.c_fight(good_plan)["status"], "pass")
        self.assertEqual(gate.c_holds(good_plan)["status"], "pass")

        bad_card_plan = {"tempo": 120.0, "plan": [dict(good_plan["plan"][0], card=True)] + good_plan["plan"][1:]}
        self.assertEqual(gate.c_fight(bad_card_plan)["status"], "fail")

        bad_hold_dur = {"tempo": 120.0, "plan": [dict(good_plan["plan"][1], dur=2.2, beats=[18, 23]), good_plan["plan"][-1]]}
        self.assertEqual(gate.c_holds(bad_hold_dur)["status"], "fail")

        bad_weak_hold = {"tempo": 120.0, "plan": [dict(good_plan["plan"][1], act=0.015, ep_act_p80=0.03), good_plan["plan"][-1]]}
        self.assertEqual(gate.c_holds(bad_weak_hold)["status"], "fail")

        # c_names: reject off-screen character in title / question / tags
        convo_ok = {
            "ep": "demon-slayer-kimetsu-no-yaiba:S5E02",
            "on_screen": ["Giyu Tomioka", "Tanjiro Kamado"],
            "question": "Why did Giyu stay away from training?",
        }
        meta_ok = {
            "ep": "demon-slayer-kimetsu-no-yaiba:S5E02",
            "title": "Giyu never forgot that promise 🥶 #shorts",
            "description": "I will prove it to you.\n\n#animeedit #anime #phonk #shorts",
            "tags": ["demonslayer", "giyu", "tanjiro", "animeedit", "anime", "phonk", "amv", "shorts"],
            "on_screen": ["Giyu Tomioka", "Tanjiro Kamado"],
        }
        self.assertEqual(gate.c_names(meta_ok, convo_ok, self.ds_lore, self.ds_known)["status"], "pass")
        self.assertEqual(gate.c_names(dict(meta_ok, title="Kyojuro goes all out #shorts"), convo_ok, self.ds_lore, self.ds_known)["status"], "fail")
        self.assertEqual(gate.c_names(dict(meta_ok, tags=["rengoku", "shorts"]), convo_ok, self.ds_lore, self.ds_known)["status"], "fail")
        self.assertEqual(gate.c_names(meta_ok, dict(convo_ok, question="Who would win: Rengoku or Muzan?"), self.ds_lore, self.ds_known)["status"], "fail")

        # c_meta: single line <= 220 ending with sentence punctuation
        self.assertEqual(gate.c_meta(meta_ok)["status"], "pass")
        self.assertEqual(gate.c_meta({"description": "Incomplete thought without end"})["status"], "fail")
        self.assertEqual(gate.c_meta({"description": "Line one.\nLine two.\n\n#shorts"})["status"], "fail")

        # c_credits: fail when cut enters credit zone
        shown = [(0, "demon-slayer-kimetsu-no-yaiba:S1E22", 185.0, 186.0)]
        self.assertEqual(gate.c_credits({"demon-slayer-kimetsu-no-yaiba:S1E22": [[180.0, 195.0]]}, shown=shown)["status"], "fail")
        self.assertEqual(gate.c_credits({"demon-slayer-kimetsu-no-yaiba:S1E22": [[10.0, 95.0]]}, shown=shown)["status"], "pass")

        # c_captions: simultaneous overlap and face-box overlap must fail
        ass_header = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1300\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Cap,Montserrat-ExtraBold,98,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H96000000,0,0,0,0,100,100,3,0,1,0,3,5,60,60,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p_ov = Path(tmp) / "overlap.ass"
            p_ov.write_text(
                ass_header
                + "Dialogue: 1,0:00:01.00,0:00:02.50,Cap,,0,0,0,,{\\pos(540,936)}FIRST LINE\n"
                + "Dialogue: 1,0:00:02.00,0:00:03.50,Cap,,0,0,0,,{\\pos(540,936)}SECOND LINE\n",
                encoding="utf-8",
            )
            self.assertEqual(gate.c_captions(str(p_ov), lines_meta=[])["status"], "fail")

            p_face = Path(tmp) / "face.ass"
            p_face.write_text(
                ass_header + "Dialogue: 1,0:00:01.00,0:00:02.00,Cap,,0,0,0,,{\\pos(540,900)}HELLO\n",
                encoding="utf-8",
            )
            bad_face_meta = [{"t": "Hello", "y": 900, "h": 112, "face_box": [300, 750, 260, 260]}]
            self.assertEqual(gate.c_captions(str(p_face), lines_meta=bad_face_meta)["status"], "fail")
            good_face_meta = [{"t": "Hello", "y": 1100, "h": 112, "face_box": [300, 750, 260, 260]}]
            self.assertEqual(gate.c_captions(str(p_face), lines_meta=good_face_meta)["status"], "pass")

    def test_scene_selection_and_finisher_quality(self):
        # 1. expand_fight_scene bridges connected episode fight shots when 210s radius is starved (< 48 shots)
        ep_shots = []
        # 20 clean shots inside 980..1150 (within 210s of talk 1177..1198)
        for idx in range(20):
            t0 = 985.0 + idx * 7.5
            ep_shots.append({"ep": "jujutsu-kaisen:S2E14", "s": t0, "e": t0 + 2.0, "act": 0.04, "act_min": 0.03, "hero": 0.02, "ban_drop": False})
        # 30 more connected fight shots earlier in the battle (620..945, gaps <= 40s)
        for idx in range(30):
            t0 = 620.0 + idx * 10.5
            ep_shots.append({"ep": "jujutsu-kaisen:S2E14", "s": t0, "e": t0 + 2.5, "act": 0.05, "act_min": 0.04, "hero": 0.04, "ban_drop": False})
        # Weak banned shots inside radius must be ignored cleanly
        ep_shots.append({"ep": "jujutsu-kaisen:S2E14", "s": 1160.5, "e": 1162.5, "act": 0.03, "act_min": 0.02, "hero": -0.05, "ban_drop": True, "ban_kind": "distant"})

        scene, _, note = action_check.expand_fight_scene(
            ep_shots, ia=1177.4, ib=1197.6, ep_p70=0.022, min_need=48, init_maxpad=120, wide_maxpad=210, act_min=0.025
        )
        self.assertGreaterEqual(len(scene), 48)
        self.assertTrue(all(not s.get("ban_drop") for s in scene))
        self.assertIn(note, ("bridged-fight", "ep-clean-fight"))

        # 2. select_impact_pool must NEVER abort when len(pool) ~ 29 and percentile < min_keep (old 29-of-30 bug)
        small_pool = [
            {"s": float(i), "impact": float(i), "act": 0.04, "hero": 0.01, "ban_drop": False}
            for i in range(29)
        ]
        kept, _, _ = action_check.select_impact_pool(small_pool, impact_pct=85.0, constrained=True, min_keep=18)
        self.assertEqual(len(kept), 18)
        self.assertGreaterEqual(min(s["impact"] for s in kept), 11.0)

        # 3. select_finisher must reject distant low-hero bright pan noise in favor of iconic combat sakuga
        cands = [
            {"s": 1160.5, "impact": 2.35, "act": 0.04, "act_min": 0.02, "hero": -0.04, "sat": 60.0, "motion": 25.0, "ban_drop": False},
            {"s": 1220.0, "impact": 1.85, "act": 0.08, "act_min": 0.06, "hero": 0.07, "sat": 85.0, "motion": 18.0, "ban_drop": False},
            {"s": 1180.0, "impact": 1.60, "act": 0.03, "act_min": -0.01, "hero": -0.03, "sat": 50.0, "motion": 2.0, "ban_drop": True},
        ]
        fin = action_check.select_finisher(cands)
        self.assertEqual(fin["s"], 1220.0)

        # 4. ordered_slice_offsets centers slices nearest pk_t instead of boring shot start
        offs = action_check.ordered_slice_offsets(100.0, 106.0, dur=1.0, pk_t=104.2, step=0.25)
        self.assertTrue(offs)
        self.assertLess(abs(offs[0] - 104.12), 0.35)

    def test_rlha_question_styling_and_debate_fallback(self):
        styled, rows = mu.style_question_ass("Is Giyu the strongest Water Hashira?", wrap_chars=22)
        self.assertEqual(rows, ["IS GIYU THE STRONGEST", "WATER HASHIRA?"])
        self.assertIn("{\\1c&H002626FF&}STRONGEST{\\1c&H00FFFFFF&}", styled)
        self.assertIn("\\N", styled)

        q_fb = mu.fallback_question(["Giyu"], talk_is_fight=True)
        ok, why = mu.validate_question(q_fb, ["Giyu Tomioka"], self.ds_known)
        self.assertTrue(ok, why)

        q_empty = mu.fallback_question([], talk_is_fight=False)
        ok2, why2 = mu.validate_question(q_empty, [], self.ds_known)
        self.assertTrue(ok2, why2)

    def test_rebuild_words_for_segs_preserves_timestamps(self):
        segs = [
            {"k": 0, "id": 10, "s": 10.0, "e": 12.0, "t": "Because I'm a ginnan!"},
            {"k": 1, "id": 11, "s": 12.5, "e": 14.0, "t": "Wait for me."},
        ]
        words = [
            {"w": "Because", "s": 10.0, "e": 10.5, "seg": 10},
            {"w": "I'm", "s": 10.5, "e": 11.0, "seg": 10},
            {"w": "a", "s": 11.0, "e": 11.3, "seg": 10},
            {"w": "ginnan!", "s": 11.3, "e": 12.0, "seg": 10},
            {"w": "Wait", "s": 12.5, "e": 13.0, "seg": 11},
            {"w": "for", "s": 13.0, "e": 13.5, "seg": 11},
            {"w": "me.", "s": 13.5, "e": 14.0, "seg": 11},
        ]
        new_segs, new_words = mu.rebuild_words_for_segs(segs, words, [0], ["Because I'm the eldest son!"], known_names=self.ds_known)
        self.assertEqual(new_segs[0]["t"], "Because I'm the eldest son!")
        seg0_w = [w for w in new_words if w["seg"] == 10]
        self.assertEqual([w["w"] for w in seg0_w], ["Because", "I'm", "the", "eldest", "son!"])
        self.assertAlmostEqual(seg0_w[0]["s"], 10.0, places=3)
        self.assertAlmostEqual(seg0_w[-1]["e"], 12.0, places=3)
        self.assertEqual([w["w"] for w in new_words if w["seg"] == 11], ["Wait", "for", "me."])

    def test_comedy_ban_and_finisher_ranking(self):
        from unittest import mock
        import types
        import numpy as np

        ranked = action_check.rank_finisher_candidates([
            {"s": 10.0, "e": 10.6, "impact": 2.9, "act": 0.09, "act_min": 0.08, "hero": 0.09, "sat": 90.0, "motion": 20.0, "ban_drop": False},
            {"s": 20.0, "e": 22.5, "impact": 2.0, "act": 0.07, "act_min": 0.05, "hero": 0.08, "sat": 80.0, "motion": 18.0, "ban_drop": False},
            {"s": 30.0, "e": 32.5, "impact": 2.4, "act": 0.05, "act_min": 0.04, "hero": 0.02, "sat": 70.0, "motion": 15.0, "ban_drop": False},
        ], min_len=1.2)
        self.assertEqual([s["s"] for s in ranked], [20.0, 30.0])

        ban_keys = list(action_check.BAN_PROMPTS.keys())
        c_idx = ban_keys.index("comedy")
        dim = len(ban_keys)
        ta = np.zeros((1, dim), dtype=float); ta[0, 0] = 1.0
        tn = np.zeros((1, dim), dtype=float); tn[0, 1] = 1.0
        tb = np.eye(dim, dtype=float)
        th = np.zeros((1, dim), dtype=float); th[0, 2] = 1.0
        tw = np.zeros((1, dim), dtype=float); tw[0, 3] = 1.0

        # Chibi gag frame: comedy_sim=0.29 is slightly below action_sim=0.30 (-0.010 >= -0.015), and > hero=0.25 - 0.015
        emb = np.zeros((1, dim), dtype=float)
        emb[0, 0] = 0.30
        emb[0, 1] = 0.22
        emb[0, 2] = 0.25
        emb[0, c_idx] = 0.29

        fake_charvis = types.SimpleNamespace(embed_images=lambda ims, batch=48: emb)
        with tempfile.TemporaryDirectory() as tmpdir, \
                mock.patch.dict(sys.modules, {"charvis": fake_charvis}), \
                mock.patch.object(action_check, "_extract_frames", return_value=[object()]), \
                mock.patch.object(action_check, "_text_embeddings", return_value=(ta, tn, ban_keys, tb, th, tw)):
            res = action_check.score_frames("fake_ep.mp4", [12.34], cache_path=f"{tmpdir}/cache.json", use_cache=False)

        self.assertEqual(res[0]["ban_kind"], "comedy")
        self.assertAlmostEqual(res[0]["ban_score"], -0.01, places=4)

        # Empty wooden room ban + 3-frame sampling on >=1.0s shots
        r_idx = ban_keys.index("room")
        emb2 = np.zeros((1, dim), dtype=float)
        emb2[0, 0] = 0.28
        emb2[0, 1] = 0.22
        emb2[0, 2] = 0.24
        emb2[0, r_idx] = 0.278
        fake_charvis2 = types.SimpleNamespace(embed_images=lambda ims, batch=48: emb2)
        with tempfile.TemporaryDirectory() as tmpdir, \
                mock.patch.dict(sys.modules, {"charvis": fake_charvis2}), \
                mock.patch.object(action_check, "_extract_frames", return_value=[object()]), \
                mock.patch.object(action_check, "_text_embeddings", return_value=(ta, tn, ban_keys, tb, th, tw)):
            res2 = action_check.score_frames("fake_ep.mp4", [45.0], cache_path=f"{tmpdir}/cache2.json", use_cache=False)
        self.assertEqual(res2[0]["ban_kind"], "room")
        self.assertEqual(len(action_check.shot_sample_times(10.0, 11.2)), 3)


if __name__ == "__main__":
    unittest.main()
