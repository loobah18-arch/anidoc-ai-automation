"""slot_run=true manual dispatch: runs exactly like a scheduled run (slot, waits, spacing gate,
all protections), never uploads off-slot, and never double-uploads with a cron run on the same day.
Also checks the sturdier odd-minute daily crons in EST and EDT."""
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import preflight_gate
import publish
from publishers import upload_slot
from publishers import youtube_publisher
from publishers.candle_gate import CandleGate

UTC = timezone.utc
WF = (ROOT / ".github" / "workflows" / "shorts_pipeline.yml").read_text(encoding="utf-8")
LATENCY = timedelta(seconds=40)
RENDER = timedelta(minutes=30)
WINTER = date(2026, 12, 4)   # EST: slot 23:00 UTC
SUMMER = date(2027, 7, 1)    # EDT: slot 22:00 UTC


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def et(day, hh, mm=0):
    """A New York wall-clock time on `day`, as UTC."""
    tz, _ = upload_slot.slot_config()
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).astimezone(UTC)


def write_history(path, entries):
    path.write_text(json.dumps([{"video_id": v, "timestamp": t.isoformat(), "status": "uploaded"}
                                for v, t in entries]), encoding="utf-8")


def daily_crons():
    out = []
    for m in re.finditer(r"- cron: '(\d+) (\d+) \* \* \*'", WF):
        out.append((int(m.group(2)), int(m.group(1))))
    return out


class TestWorkflowWiring(unittest.TestCase):
    def test_slot_run_input_is_boolean_default_false(self):
        m = re.search(r"\n      slot_run:\n((?:        .*\n)+)", WF)
        self.assertIsNotNone(m)
        self.assertIn("type: boolean", m.group(1))
        self.assertIn("default: false", m.group(1))

    def test_slot_run_is_not_bypassed_and_turns_the_slot_on_everywhere(self):
        self.assertIn("PREFLIGHT_BYPASS: ${{ github.event_name != 'schedule' && !inputs.from_timer && !inputs.slot_run && 'true' || '' }}", WF)
        slot_lines = [l for l in WF.splitlines() if l.strip().startswith("UPLOAD_SLOT:")]
        self.assertEqual(len(slot_lines), 2)  # preflight and publish
        for l in slot_lines:
            self.assertIn("inputs.slot_run ||", l)
            self.assertIn("github.event_name == 'schedule' || inputs.from_timer", l)
        strict = [l for l in WF.splitlines() if l.strip().startswith("UPLOAD_SLOT_STRICT:")]
        self.assertEqual(len(strict), 2)
        for l in strict:
            self.assertIn("inputs.slot_run && '1'", l)

    def test_slot_run_uploads_like_a_scheduled_run_and_timer_keeps_it(self):
        conds = re.findall(r"if: \(github.event_name == 'schedule' \|\| inputs.slot_run \|\| github.event.inputs.upload == 'true'\)", WF)
        self.assertEqual(len(conds), 2)   # history refresh + upload step
        self.assertIn("-f slot_run=${{ inputs.slot_run && 'true' || 'false' }}", WF)

    def test_backstop_kept_and_daily_crons_use_odd_minutes(self):
        self.assertIn("- cron: '0 */2 * * *'", WF)
        crons = daily_crons()
        self.assertGreaterEqual(len(crons), 4)
        for hh, mm in crons:
            self.assertEqual(mm % 2, 1, (hh, mm))

    def test_at_least_three_runs_2_to_4h_before_the_slot_in_est_and_edt(self):
        for day in (WINTER, SUMMER, date(2027, 3, 14), date(2027, 11, 7)):
            slot = upload_slot.slot_on_date(day)
            before = [slot - utc(day.year, day.month, day.day, hh, mm) for hh, mm in daily_crons()]
            in_band = [b for b in before if timedelta(hours=2) <= b <= timedelta(hours=4)]
            self.assertGreaterEqual(len(in_band), 3, day)

    def test_every_daily_cron_renders_for_the_same_days_slot(self):
        # yesterday's slot upload in history: each cron run must proceed (inline wait or render now), never skip
        for day in (WINTER, SUMMER, date(2027, 3, 13), date(2027, 11, 7)):
            with tempfile.TemporaryDirectory() as tmp:
                hist = Path(tmp) / "h.json"
                write_history(hist, [("y", upload_slot.slot_on_date(day - timedelta(days=1)) + LATENCY)])
                for hh, mm in daily_crons():
                    d = preflight_gate.decide_slot(hist, now=utc(day.year, day.month, day.day, hh, mm))
                    self.assertTrue(d["proceed"], (day, hh, mm, d["reason"]))
                    self.assertEqual(upload_slot.parse_utc(d["slot_at"]), upload_slot.slot_on_date(day))


class TestPreflightMain(unittest.TestCase):
    def _run(self, env):
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=False), \
             patch.object(preflight_gate, "decide_slot", return_value={"proceed": False, "sleep_seconds": 0, "elapsed_hours": 1,
                                                                        "last_video_id": "x", "reason": "slot"}) as ds, \
             patch.object(preflight_gate, "decide", return_value={"proceed": True, "sleep_seconds": 0, "elapsed_hours": 1,
                                                                   "last_video_id": "x", "reason": "plain"}) as dd, \
             redirect_stdout(out):
            for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
                os.environ.pop(k, None)
            preflight_gate.main()
        return ds, dd, out.getvalue()

    def test_slot_run_env_uses_strict_decide_slot(self):
        ds, dd, _ = self._run({"PREFLIGHT_BYPASS": "", "UPLOAD_SLOT": "1", "UPLOAD_SLOT_STRICT": "1"})
        ds.assert_called_once_with(strict=True)
        dd.assert_not_called()

    def test_scheduled_env_uses_plain_decide_slot(self):
        ds, dd, _ = self._run({"PREFLIGHT_BYPASS": "", "UPLOAD_SLOT": "1", "UPLOAD_SLOT_STRICT": ""})
        ds.assert_called_once_with(strict=False)

    def test_plain_manual_dispatch_still_bypasses(self):
        ds, dd, out = self._run({"PREFLIGHT_BYPASS": "true", "UPLOAD_SLOT": "", "UPLOAD_SLOT_STRICT": ""})
        ds.assert_not_called()
        dd.assert_not_called()
        self.assertIn("PREFLIGHT_BYPASS", out)


class TestStrictPreflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = Path(self.tmp.name) / "h.json"
        write_history(self.hist, [("y", upload_slot.slot_on_date(WINTER - timedelta(days=1)) + LATENCY)])

    def tearDown(self):
        self.tmp.cleanup()

    def test_morning_dispatch_hands_off_to_the_timer_at_the_release(self):
        d = preflight_gate.decide_slot(self.hist, now=et(WINTER, 9), strict=True)
        self.assertFalse(d["proceed"])
        self.assertEqual(upload_slot.parse_utc(d["due_at"]), et(WINTER, 16))
        self.assertEqual(d, preflight_gate.decide_slot(self.hist, now=et(WINTER, 9)))   # same as a scheduled run

    def test_afternoon_dispatch_waits_inline_like_the_cron(self):
        d = preflight_gate.decide_slot(self.hist, now=et(WINTER, 14), strict=True)
        self.assertTrue(d["proceed"])
        self.assertEqual(d["sleep_seconds"], 2 * 3600 + 1)
        self.assertEqual(d, preflight_gate.decide_slot(self.hist, now=et(WINTER, 14)))

    def test_dispatch_after_release_renders_at_once_until_17_et(self):
        for hh, mm in ((16, 30), (17, 0)):
            d = preflight_gate.decide_slot(self.hist, now=et(WINTER, hh, mm), strict=True)
            self.assertTrue(d["proceed"], (hh, mm))
            self.assertEqual(d["sleep_seconds"], 0)
            self.assertEqual(upload_slot.parse_utc(d["slot_at"]), et(WINTER, 18))

    def test_late_dispatch_rolls_to_tomorrows_slot_instead_of_uploading_late(self):
        for hh, mm in ((17, 1), (17, 45), (18, 10), (23, 0)):
            d = preflight_gate.decide_slot(self.hist, now=et(WINTER, hh, mm), strict=True)
            self.assertFalse(d["proceed"], (hh, mm))
            self.assertEqual(upload_slot.parse_utc(d["slot_at"]), et(WINTER + timedelta(days=1), 18))
        # a scheduled run at 18:10 ET would still render for today's slot (unchanged behaviour)
        self.assertEqual(upload_slot.parse_utc(preflight_gate.decide_slot(self.hist, now=et(WINTER, 18, 10))["slot_at"]),
                         et(WINTER, 18))

    def test_edt_window_is_the_same_wall_clock(self):
        write_history(self.hist, [("y", upload_slot.slot_on_date(SUMMER - timedelta(days=1)) + LATENCY)])
        self.assertTrue(preflight_gate.decide_slot(self.hist, now=et(SUMMER, 17, 0), strict=True)["proceed"])
        self.assertFalse(preflight_gate.decide_slot(self.hist, now=et(SUMMER, 17, 5), strict=True)["proceed"])

    def test_strict_skips_a_slot_the_spacing_wait_would_push_off_window(self):
        # spring-forward day: the 23 h day is shorter than the 23.75 h spacing threshold
        day = date(2027, 3, 14)
        write_history(self.hist, [("y", upload_slot.slot_on_date(day - timedelta(days=1)) + LATENCY)])
        d = preflight_gate.decide_slot(self.hist, now=et(day, 15), strict=True)
        self.assertEqual(upload_slot.parse_utc(d["slot_at"]), upload_slot.slot_on_date(day + timedelta(days=1)))
        plain = preflight_gate.decide_slot(self.hist, now=et(day, 15))
        self.assertEqual(upload_slot.parse_utc(plain["slot_at"]), upload_slot.slot_on_date(day))


class TestNoDoubleUpload(unittest.TestCase):
    """A cron run and a slot_run dispatch on the same day upload once. The concurrency group runs them one
    after the other; each preflight reads the newest history, and the upload-time candle gate re-checks."""

    def run_day(self, hist, order, day):
        uploads = []
        t = {"cron": et(day, 14, 17), "dispatch": et(day, 15, 30)}
        clock = min(t.values())
        for who in order:
            clock = max(clock, t[who])
            d = preflight_gate.decide_slot(hist, now=clock, strict=(who == "dispatch"))
            if not d["proceed"]:
                continue
            slot = upload_slot.parse_utc(d["slot_at"])
            clock += timedelta(seconds=d["sleep_seconds"]) + RENDER
            clock += timedelta(seconds=upload_slot.hold_seconds(clock, slot))
            recs = json.loads(hist.read_text())
            last = upload_slot.parse_utc(recs[-1]["timestamp"])
            sp = CandleGate().evaluate_upload_spacing((clock - last).total_seconds() / 3600.0,
                                                      publish.SLOT_MIN_SPACING_HOURS)
            if not sp["can_upload"]:
                continue
            clock += LATENCY
            recs.append({"video_id": f"{who}-{day}", "timestamp": clock.isoformat(), "status": "uploaded"})
            hist.write_text(json.dumps(recs))
            uploads.append((who, clock))
        return uploads

    def test_cron_then_dispatch_and_dispatch_then_cron(self):
        for day in (WINTER, SUMMER):
            for order in (("cron", "dispatch"), ("dispatch", "cron")):
                with tempfile.TemporaryDirectory() as tmp:
                    hist = Path(tmp) / "h.json"
                    write_history(hist, [("y", upload_slot.slot_on_date(day - timedelta(days=1)) + LATENCY)])
                    ups = self.run_day(hist, order, day)
                    self.assertEqual(len(ups), 1, (day, order, ups))
                    self.assertEqual(ups[0][0], order[0])
                    self.assertTrue(upload_slot.in_window(ups[0][1], upload_slot.slot_on_date(day)))

    def test_dispatch_after_the_cron_uploaded_targets_tomorrow(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "h.json"
            write_history(hist, [("cron", et(WINTER, 18) + LATENCY)])
            for hh, mm in ((18, 5), (19, 0), (23, 30)):
                d = preflight_gate.decide_slot(hist, now=et(WINTER, hh, mm), strict=True)
                self.assertFalse(d["proceed"])
                self.assertEqual(upload_slot.parse_utc(d["slot_at"]), et(WINTER + timedelta(days=1), 18))

    def test_upload_time_gate_blocks_a_second_render_that_slipped_through(self):
        # both preflights passed before either upload; the second reaches publish after the first uploaded
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "h.json"
            write_history(hist, [("first", datetime.now(UTC) - timedelta(minutes=10))])
            yt = MagicMock()
            yt.videos.return_value.list.return_value.execute.side_effect = RuntimeError("API down")
            gate = CandleGate(state_file=Path(tmp) / "s.json", history_file=hist,
                              min_spacing_hours=publish.SLOT_MIN_SPACING_HOURS)
            with patch.object(youtube_publisher, "validate_shorts_video", return_value=(True, "")):
                vid = Path(tmp) / "v.mp4"
                vid.write_bytes(b"x")
                res = youtube_publisher.upload_video_with_block_retry(
                    vid, "t", "d", [], youtube_client=yt, gate_check=True, candle_gate=gate,
                    upload_deadline=datetime.now(UTC) + timedelta(minutes=20))
            self.assertEqual(res["status"], "deferred_candle_gate")
            yt.videos.return_value.insert.assert_not_called()


class TestStrictPublish(unittest.TestCase):
    SLOT = "2026-12-04T23:00:00Z"

    def test_window_check(self):
        s = upload_slot.parse_utc(self.SLOT)
        self.assertTrue(publish.strict_slot_check(self.SLOT, now=s + timedelta(minutes=19))["ok"])
        self.assertTrue(publish.strict_slot_check(self.SLOT, now=s - timedelta(minutes=20))["ok"])
        self.assertFalse(publish.strict_slot_check(self.SLOT, now=s + timedelta(minutes=21))["ok"])
        self.assertFalse(publish.strict_slot_check(self.SLOT, now=s - timedelta(hours=3))["ok"])
        self.assertEqual(publish.strict_slot_check(self.SLOT, now=s)["deadline"], s + timedelta(minutes=20))

    def _upload(self, deadline, spacing_wait=0, blocked_first=False):
        yt = MagicMock()
        gate = MagicMock()
        ce = {"can_upload": spacing_wait == 0, "requires_spacing_sleep": spacing_wait > 0,
              "spacing_sleep_seconds": spacing_wait}
        gate.evaluate_live_channel.return_value = {"candle_evaluation": ce}
        req = MagicMock(spec=["execute"])
        req.execute.return_value = {"id": "abc"}
        yt.videos.return_value.insert.return_value = req
        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "v.mp4"
            vid.write_bytes(b"x")
            st = [(True, "copyright", {})] if blocked_first else []
            st.append((False, None, {}))
            with patch.object(youtube_publisher, "validate_shorts_video", return_value=(True, "")), \
                 patch.object(youtube_publisher, "check_youtube_video_status", side_effect=st), \
                 patch.object(youtube_publisher, "delete_blocked_youtube_video"), \
                 patch.object(youtube_publisher, "remediate_video_for_retry", side_effect=lambda a, b, n: a), \
                 patch("time.sleep") as slp:
                res = youtube_publisher.upload_video_with_block_retry(
                    vid, "t", "d", [], youtube_client=yt, gate_check=True, candle_gate=gate,
                    upload_deadline=deadline)
        return res, yt, slp

    def test_in_window_uploads(self):
        res, yt, _ = self._upload(datetime.now(UTC) + timedelta(minutes=15))
        self.assertEqual(res["status"], "success")

    def test_past_deadline_never_uploads(self):
        res, yt, _ = self._upload(datetime.now(UTC) - timedelta(seconds=1))
        self.assertEqual(res["status"], "deferred_off_slot")
        yt.videos.return_value.insert.assert_not_called()

    def test_spacing_wait_past_the_window_is_not_slept_or_uploaded(self):
        res, yt, slp = self._upload(datetime.now(UTC) + timedelta(minutes=10), spacing_wait=25 * 60)
        self.assertEqual(res["status"], "deferred_off_slot")
        slp.assert_not_called()
        yt.videos.return_value.insert.assert_not_called()

    def test_block_retry_after_the_window_is_not_attempted(self):
        deadline = datetime.now(UTC) + timedelta(minutes=5)
        real_now = datetime.now
        calls = {"n": 0}

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                calls["n"] += 1
                # first deadline check passes; after the blocked attempt the clock is past the window
                return deadline - timedelta(minutes=1) if calls["n"] <= 1 else deadline + timedelta(minutes=1)

        with patch("datetime.datetime", Clock):
            res, yt, _ = self._upload(deadline, blocked_first=True)
        self.assertEqual(res["status"], "deferred_off_slot")
        self.assertEqual(yt.videos.return_value.insert.call_count, 1)

    def test_no_deadline_keeps_old_behaviour(self):
        res, yt, _ = self._upload(None)
        self.assertEqual(res["status"], "success")

    def test_publish_main_exits_without_upload_when_strict_render_is_late(self):
        src = (ROOT / "publish.py").read_text(encoding="utf-8")
        self.assertIn("if privacy == 'public' and (slot_enabled() or slot_strict()):", src)
        self.assertIn("upload_deadline=deadline", src)
        with patch.dict(os.environ, {"UPLOAD_SLOT_STRICT": "1"}):
            self.assertTrue(publish.slot_strict())
        with patch.dict(os.environ, {"UPLOAD_SLOT_STRICT": ""}):
            self.assertFalse(publish.slot_strict())


if __name__ == "__main__":
    unittest.main()
