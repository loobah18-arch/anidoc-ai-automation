"""
Daily upload slot (sits on top of the 24 h spacing gate, never replaces it).

The public upload should land at a fixed local time every day, by default
6:00 PM America/New_York (US evening peak), within +/- SLOT_TOLERANCE_MIN.
All slot math is done with zoneinfo, so the same 18:00 wall-clock time is
23:00 UTC in winter (EST) and 22:00 UTC in summer (EDT).

How it is used:
  * preflight_gate.py picks the target slot, releases the render
    SLOT_RENDER_LEAD_MIN before it, and checks the spacing gate as of the
    moment the upload will happen (the slot), not as of the render start.
  * publish.py holds the finished render until the slot, then hands it to the
    normal protected upload (candle gate spacing / Layer 1 / Layer 2, Shorts
    validation, block delete + retry, history).

Env overrides: UPLOAD_SLOT_TZ (IANA name), UPLOAD_SLOT_TIME (HH:MM).
"""

import os
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

DEFAULT_SLOT_TZ = "America/New_York"
DEFAULT_SLOT_TIME = "18:00"
SLOT_TOLERANCE_MIN = 20        # the upload must land within slot +/- 20 min
SLOT_RENDER_LEAD_MIN = 120     # render starts this long before the slot (1 try is 8-30 min, up to 3 tries)
SLOT_MAX_HOLD_MIN = SLOT_RENDER_LEAD_MIN + 30   # publish.py never holds longer than this
SLOT_STRICT_MIN_LEAD_MIN = 60  # slot_run dispatch: a slot needs >= 60 min left to render, else the next day's slot
SLOT_REUSE_GUARD_HOURS = 12    # a slot that already got an upload (within 12 h before it) is not reused


def slot_config():
    tz_name = (os.environ.get("UPLOAD_SLOT_TZ") or DEFAULT_SLOT_TZ).strip()
    raw = (os.environ.get("UPLOAD_SLOT_TIME") or DEFAULT_SLOT_TIME).strip()
    hh, mm = raw.split(":")
    return ZoneInfo(tz_name), dtime(int(hh), int(mm))


def slot_on_date(day, tz=None, at=None):
    """The slot on a local calendar date, as an aware UTC datetime."""
    if tz is None or at is None:
        ctz, cat = slot_config()
        tz, at = tz or ctz, at or cat
    local = datetime(day.year, day.month, day.day, at.hour, at.minute, tzinfo=tz)
    return local.astimezone(timezone.utc)


def iter_slots(now, tz=None, at=None, days=4):
    """Slots from the local day before `now` onward (UTC, ascending)."""
    if tz is None or at is None:
        ctz, cat = slot_config()
        tz, at = tz or ctz, at or cat
    local_today = now.astimezone(tz).date()
    for d in range(-1, days):
        yield slot_on_date(local_today + timedelta(days=d), tz, at)


def upcoming_slot(now, tolerance_min=SLOT_TOLERANCE_MIN, tz=None, at=None):
    """Earliest slot whose window has not closed yet (now <= slot + tolerance)."""
    for s in iter_slots(now, tz, at):
        if now <= s + timedelta(minutes=tolerance_min):
            return s
    raise RuntimeError("no upcoming slot found")  # unreachable


def in_window(t, slot, tolerance_min=SLOT_TOLERANCE_MIN):
    return abs((t - slot).total_seconds()) <= tolerance_min * 60


def fmt_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(raw):
    ts = str(raw).strip()
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def hold_seconds(now, slot, max_hold_min=SLOT_MAX_HOLD_MIN):
    """Seconds publish.py should wait before uploading. 0 when the slot has
    arrived or passed; 0 (no hold) when the slot is implausibly far away."""
    wait = (slot - now).total_seconds()
    if wait <= 0 or wait > max_hold_min * 60:
        return 0
    return int(wait) + 1
