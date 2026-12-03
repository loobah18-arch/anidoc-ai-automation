"""Daily 6 PM America/New_York upload slot, layered on the 24 h spacing gate (DST-aware)."""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import preflight_gate
import publish
from publishers import upload_slot
from publishers.candle_gate import CandleGate
from publishers.youtube_publisher import remediate_metadata_for_retry

UTC = timezone.utc
CRON_SLOT_RUN = (19, 17)          # '17 19 * * *'
LATENCY = timedelta(seconds=40)   # insert -> YouTube publishedAt


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def write_history(path, ts, vid="prev123"):
    path.write_text(json.dumps([{"video_id": vid, "timestamp": ts.isoformat(), "status": "uploaded"}]),
                    encoding="utf-8")


class TestSlotMath(unittest.TestCase):
    def test_slot_is_6pm_new_york_in_est_and_edt(self):
        # EST (UTC-5): 23:00 UTC = 4:30 AM IST next day
        self.assertEqual(upload_slot.slot_on_date(date(2026, 12, 3)), utc(2026, 12, 3, 23, 0))
        # EDT (UTC-4): 22:00 UTC
        self.assertEqual(upload_slot.slot_on_date(date(2027, 7, 1)), utc(2027, 7, 1, 22, 0))

    def test_slot_follows_both_dst_switches(self):
        # 2027: spring forward Sun 14 Mar, fall back Sun 7 Nov
        self.assertEqual(upload_slot.slot_on_date(date(2027, 3, 13)), utc(2027, 3, 13, 23, 0))
        self.assertEqual(upload_slot.slot_on_date(date(2027, 3, 14)), utc(2027, 3, 14, 22, 0))
        self.assertEqual(upload_slot.slot_on_date(date(2027, 11, 6)), utc(2027, 11, 6, 22, 0))
        self.assertEqual(upload_slot.slot_on_date(date(2027, 11, 7)), utc(2027, 11, 7, 23, 0))

    def test_upcoming_slot_respects_window(self):
        s = utc(2026, 12, 3, 23, 0)
        self.assertEqual(upload_slot.upcoming_slot(utc(2026, 12, 3, 23, 19)), s)
        self.assertEqual(upload_slot.upcoming_slot(utc(2026, 12, 3, 23, 21)), utc(2026, 12, 4, 23, 0))

    def test_daily_cron_starts_early_enough_in_est_and_edt(self):
        lead = timedelta(minutes=upload_slot.SLOT_RENDER_LEAD_MIN)
        inline = timedelta(hours=preflight_gate.DEFAULT_MAX_INLINE_WAIT_HOURS)
        for day in (date(2026, 12, 3), date(2027, 3, 13), date(2027, 3, 14), date(2027, 7, 1),
                    date(2027, 11, 6), date(2027, 11, 7)):
            run = utc(day.year, day.month, day.day, *CRON_SLOT_RUN)
            release = upload_slot.slot_on_date(day) - lead
            self.assertGreater(release, run, day)                    # starts before the render release...
            self.assertLessEqual(release - run, inline, day)        # ...and close enough to wait inline


class TestPreflightSlot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hist = Path(self.tmp.name) / "history.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_est_run_waits_inline_until_release(self):
        write_history(self.hist, utc(2026, 12, 2, 23, 0) + LATENCY)
        d = preflight_gate.decide_slot(self.hist, now=utc(2026, 12, 3, 19, 17))
        self.assertTrue(d["proceed"])
        self.assertEqual(d["slot_at"], "2026-12-03T23:00:00Z")
        self.assertEqual(d["sleep_seconds"], int((utc(2026, 12, 3, 21, 0) - utc(2026, 12, 3, 19, 17)).total_seconds()) + 1)

    def test_edt_run_waits_inline_until_release(self):
        write_history(self.hist, utc(2027, 6, 30, 22, 0) + LATENCY)
        d = preflight_gate.decide_slot(self.hist, now=utc(2027, 7, 1, 19, 17))
        self.assertTrue(d["proceed"])
        self.assertEqual(d["slot_at"], "2027-07-01T22:00:00Z")
        self.assertEqual(d["sleep_seconds"], 43 * 60 + 1)

    def test_after_todays_upload_waits_for_tomorrows_slot(self):
        write_history(self.hist, utc(2026, 12, 3, 23, 0) + LATENCY)
        d = preflight_gate.decide_slot(self.hist, now=utc(2026, 12, 3, 23, 10))
        self.assertFalse(d["proceed"])
        self.assertEqual(d["slot_at"], "2026-12-04T23:00:00Z")
        self.assertEqual(d["due_at"], "2026-12-04T21:00:00Z")
        self.assertEqual(d["remaining_seconds"], int((utc(2026, 12, 4, 21, 0) - utc(2026, 12, 3, 23, 10)).total_seconds()))

    def test_spacing_hard_block_moves_to_next_slot(self):
        # off-schedule upload at 11 PM ET: today's slot is only 19 h later -> spacing blocks it
        write_history(self.hist, utc(2026, 12, 3, 4, 0))
        d = preflight_gate.decide_slot(self.hist, now=utc(2026, 12, 3, 19, 17))
        self.assertEqual(d["slot_at"], "2026-12-04T23:00:00Z")
        self.assertFalse(d["proceed"])

    def test_no_history_targets_todays_slot(self):
        d = preflight_gate.decide_slot(self.hist, now=utc(2026, 12, 3, 21, 30))
        self.assertTrue(d["proceed"])
        self.assertEqual(d["sleep_seconds"], 0)
        self.assertEqual(d["slot_at"], "2026-12-03T23:00:00Z")

    def test_existing_spacing_decide_unchanged(self):
        write_history(self.hist, utc(2026, 11, 26, 10, 0))
        d = preflight_gate.decide(self.hist, now=utc(2026, 11, 27, 4, 0))
        self.assertEqual(d["due_at"], "2026-11-27T09:45:00Z")
        self.assertNotIn("slot_at", d)


def simulate(start, days, min_spacing_hours, render_min=30):
    """One run per day at the 19:17 UTC cron: preflight -> render -> publish hold -> candle spacing -> upload.
    Returns [(slot, published_at)]."""
    gate = CandleGate(min_spacing_hours=min_spacing_hours)
    with tempfile.TemporaryDirectory() as tmp:
        hist = Path(tmp) / "h.json"
        last = upload_slot.slot_on_date(start - timedelta(days=1)) + LATENCY
        out = []
        for i in range(days):
            day = start + timedelta(days=i)
            write_history(hist, last)
            now = utc(day.year, day.month, day.day, *CRON_SLOT_RUN)
            d = preflight_gate.decide_slot(hist, now=now)
            assert d["proceed"], (day, d)
            t = now + timedelta(seconds=d["sleep_seconds"]) + timedelta(minutes=render_min)
            slot = upload_slot.parse_utc(d["slot_at"])
            t += timedelta(seconds=upload_slot.hold_seconds(t, slot))
            sp = gate.evaluate_upload_spacing((t - last).total_seconds() / 3600.0, min_spacing_hours)
            if sp["requires_spacing_sleep"]:
                t += timedelta(seconds=sp["spacing_sleep_seconds"])
            else:
                assert sp["can_upload"], (day, sp)
            last = t + LATENCY
            out.append((slot, last))
        return out


class TestDailyCadenceAcrossDst(unittest.TestCase):
    def test_fall_back_month_stays_in_window(self):
        for slot, pub in simulate(date(2027, 10, 20), 30, publish.SLOT_MIN_SPACING_HOURS):
            self.assertTrue(upload_slot.in_window(pub, slot), (slot, pub))

    def test_spring_forward_month(self):
        res = simulate(date(2027, 2, 25), 30, publish.SLOT_MIN_SPACING_HOURS)
        self.assertEqual(len({s.date() for s, _ in res}), 30)   # one upload every day
        late = [(s, p) for s, p in res if not upload_slot.in_window(p, s)]
        # the 23 h spring-forward day is shorter than the 23.75 h spacing guard: spacing wins (~6:45 PM EDT),
        # then each day comes back 15 min earlier; only that day and the next fall outside +/-20 min
        self.assertEqual([s.date() for s, _ in late], [date(2027, 3, 14), date(2027, 3, 15)])
        for s, p in res:
            self.assertGreaterEqual(p, s)
            self.assertLess(p - s, timedelta(minutes=50))

    def test_strict_24h_threshold_would_drift_out_of_window(self):
        res = simulate(date(2026, 12, 1), 45, 24.0)
        self.assertFalse(upload_slot.in_window(res[-1][1], res[-1][0]))


class TestPublishHold(unittest.TestCase):
    def test_holds_until_slot(self):
        sleep = MagicMock()
        r = publish.hold_until_slot(now=utc(2026, 12, 3, 21, 50), sleep=sleep, slot_at="2026-12-03T23:00:00Z")
        sleep.assert_called_once_with(70 * 60 + 1)
        self.assertEqual(r["late_min"], 0.0)

    def test_late_render_uploads_without_hold(self):
        sleep = MagicMock()
        r = publish.hold_until_slot(now=utc(2026, 12, 3, 23, 40), sleep=sleep, slot_at="2026-12-03T23:00:00Z")
        sleep.assert_not_called()
        self.assertEqual(r["late_min"], 40.0)

    def test_never_holds_for_a_far_slot(self):
        sleep = MagicMock()
        publish.hold_until_slot(now=utc(2026, 12, 3, 12, 0), sleep=sleep, slot_at="2026-12-03T23:00:00Z")
        sleep.assert_not_called()


class TestSafetyLayersKept(unittest.TestCase):
    def test_candle_gate_default_threshold_is_still_24h(self):
        self.assertEqual(CandleGate().min_spacing_hours, 24.0)

    def test_candle_gate_slot_threshold_used_in_local_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "h.json"
            pub = datetime.now(UTC) - timedelta(hours=23.9)
            write_history(hist, pub)
            yt = MagicMock()
            yt.videos.return_value.list.return_value.execute.side_effect = RuntimeError("API down")
            strict = CandleGate(state_file=Path(tmp) / "s1.json", history_file=hist).evaluate_live_channel(yt)
            slot = CandleGate(state_file=Path(tmp) / "s2.json", history_file=hist,
                              min_spacing_hours=23.75).evaluate_live_channel(yt)
            self.assertTrue(strict["candle_evaluation"]["requires_spacing_sleep"])
            self.assertTrue(slot["candle_evaluation"]["can_upload"])

    def test_retry_metadata_remediation_runs(self):
        t, d, tags = remediate_metadata_for_retry("Gojo vs Sukuna #shorts", "desc", ["jjk", "anime"], 1)
        self.assertIn("#Shorts", t)
        self.assertNotIn("jjk", tags)


if __name__ == "__main__":
    unittest.main()
