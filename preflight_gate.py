#!/usr/bin/env python3
"""
24-Hour Spacing Pre-flight Gate (Layer 0 front-runner for the anime Shorts pipeline).

Reuses candle_gate.CandleGate.evaluate_upload_spacing() so the workflow can
skip the entire expensive pipeline (tests, TTS, PO token, 5-tier download,
render) when fewer than 24 hours have elapsed since the last successful
YouTube upload — instead of discovering that at the upload step.

Decision matrix (fail-open by design, mirroring candle_gate.py):
  - no history / no valid entries / parse error  -> proceed (fail-open)
  - elapsed >= 24h                               -> proceed
  - remaining <= 30 min                          -> inline sleep, then proceed
  - otherwise                                    -> skip pipeline (proceed=false)

Daily slot layer (UPLOAD_SLOT=1, scheduled and timer runs): on top of the
spacing gate, the render is released SLOT_RENDER_LEAD_MIN before the daily
slot (6:00 PM America/New_York) and publish.py holds the upload until the
slot. The spacing gate is evaluated at the moment the upload will happen.
See decide_slot().

Manual workflow_dispatch runs set PREFLIGHT_BYPASS to always proceed, unless they
are dispatched with slot_run=true: those run exactly like a scheduled run
(UPLOAD_SLOT=1, no bypass) and add UPLOAD_SLOT_STRICT=1, which only targets a
slot that still leaves SLOT_STRICT_MIN_LEAD_MIN to render and whose spacing gate
is clear by the end of the slot window; otherwise the next day's slot is used.
Exit code is always 0; the decision is carried via the `proceed` GitHub
Actions output so downstream `if:` conditions stay simple.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from publishers.candle_gate import CandleGate
from publishers import upload_slot

DEFAULT_HISTORY = Path(__file__).resolve().parent / "metadata" / "youtube_upload_history.json"
DEFAULT_MIN_SPACING_HOURS = 23.75  # render takes ~10-12 min; upload step lands right at >=24.0h
DEFAULT_MAX_INLINE_WAIT_HOURS = 2.5  # covers the 2-hour cron window completely
HARD_SLEEP_CAP_SECONDS = 9000  # 2.5 hours max inline wait (below the job's 160-min timeout)


def _parse_timestamp(raw: str) -> datetime:
    ts = raw.strip()
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _last_valid_upload(records):
    """Latest entry representing a real successful upload. Skips dry-run ids,
    non-uploaded statuses, and entries without a usable timestamp (fail-open
    direction: a stricter filter errs toward re-running, and the upload step's
    candle gate still enforces Layer 0 anyway)."""
    for rec in reversed(records if isinstance(records, list) else []):
        if not isinstance(rec, dict):
            continue
        vid = str(rec.get("video_id") or "")
        if not vid or vid.startswith("dry_run"):
            continue
        if rec.get("status") != "uploaded":
            continue
        raw_ts = rec.get("timestamp")
        if not raw_ts or not isinstance(raw_ts, str):
            continue
        return rec, raw_ts
    return None, None


def decide(
    history_path=DEFAULT_HISTORY,
    now=None,
    min_spacing_hours: float = DEFAULT_MIN_SPACING_HOURS,
    max_inline_wait_hours: float = DEFAULT_MAX_INLINE_WAIT_HOURS,
) -> dict:
    """Pure decision function (no sleeping, no side effects) for testability."""
    now = now or datetime.now(timezone.utc)

    try:
        history = Path(history_path)
        records = json.loads(history.read_text(encoding="utf-8")) if history.exists() else []
    except Exception as exc:
        return {"proceed": True, "sleep_seconds": 0, "elapsed_hours": None,
                "last_video_id": None, "reason": f"fail-open: unreadable history ({exc})"}

    rec, raw_ts = _last_valid_upload(records)
    if rec is None:
        return {"proceed": True, "sleep_seconds": 0, "elapsed_hours": None,
                "last_video_id": None, "reason": "no prior successful upload found; pipeline cleared"}

    try:
        published_at = _parse_timestamp(raw_ts)
    except Exception as exc:
        return {"proceed": True, "sleep_seconds": 0, "elapsed_hours": None,
                "last_video_id": rec.get("video_id"),
                "reason": f"fail-open: unparseable timestamp {raw_ts!r} ({exc})"}

    elapsed_hours = max((now - published_at).total_seconds() / 3600.0, 0.0)
    spacing = CandleGate().evaluate_upload_spacing(
        elapsed_hours, min_spacing_hours, max_inline_wait_hours
    )

    base = {"elapsed_hours": round(elapsed_hours, 2), "last_video_id": rec.get("video_id")}
    if spacing["can_upload"]:
        return {**base, "proceed": True, "sleep_seconds": 0, "reason": spacing["recommendation"]}
    if spacing["requires_spacing_sleep"]:
        return {**base, "proceed": True,
                "sleep_seconds": min(spacing["spacing_sleep_seconds"], HARD_SLEEP_CAP_SECONDS),
                "reason": spacing["recommendation"]}
    remaining = max(int(round((min_spacing_hours - elapsed_hours) * 3600)), 0)
    due_at = published_at + timedelta(hours=min_spacing_hours)
    return {**base, "proceed": False, "sleep_seconds": 0, "remaining_seconds": remaining,
            "due_at": due_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "reason": spacing["recommendation"]}


def decide_slot(
    history_path=DEFAULT_HISTORY,
    now=None,
    min_spacing_hours: float = DEFAULT_MIN_SPACING_HOURS,
    max_inline_wait_hours: float = DEFAULT_MAX_INLINE_WAIT_HOURS,
    lead_min: int = upload_slot.SLOT_RENDER_LEAD_MIN,
    tolerance_min: int = upload_slot.SLOT_TOLERANCE_MIN,
    tz=None,
    at=None,
    strict: bool = False,
    strict_min_lead_min: int = upload_slot.SLOT_STRICT_MIN_LEAD_MIN,
) -> dict:
    """Slot layer on top of the 24 h spacing gate (pure, no sleeping).

    1. Target slot = earliest daily slot whose window is still open, that has
       not already been served (no upload within SLOT_REUSE_GUARD_HOURS before
       it) and that the spacing gate does not hard-block when evaluated at the
       upload moment max(slot, now). A slot the spacing gate would only delay
       (within the inline window) is kept: the upload-time candle gate then
       waits out the remainder (e.g. the 23 h spring-forward day).
    2. Release the render `lead_min` before that slot: proceed now, sleep
       inline if the release is within the inline window, otherwise skip and
       hand the exact_due_timer the release time.
    strict (slot_run dispatches): a slot is only targeted when now is at least
    `strict_min_lead_min` before it and the spacing gate is already clear at the
    end of its window (no spacing wait could push the upload off-slot).
    """
    now = now or datetime.now(timezone.utc)
    if tz is None or at is None:
        ctz, cat = upload_slot.slot_config()
        tz, at = tz or ctz, at or cat

    published_at = None
    last_id = None
    try:
        history = Path(history_path)
        records = json.loads(history.read_text(encoding="utf-8")) if history.exists() else []
        rec, raw_ts = _last_valid_upload(records)
        if rec is not None:
            last_id = rec.get("video_id")
            published_at = _parse_timestamp(raw_ts)
    except Exception:
        published_at = None  # fail-open like decide(); the upload-time candle gate still enforces Layer 0

    gate = CandleGate()
    target = None
    spacing = None
    for s in upload_slot.iter_slots(now, tz, at, days=5):
        if now > s + timedelta(minutes=tolerance_min):
            continue  # window closed
        if strict and now > s - timedelta(minutes=strict_min_lead_min):
            continue  # strict: too little time left to render before this slot
        if published_at is not None:
            if (s - published_at).total_seconds() < upload_slot.SLOT_REUSE_GUARD_HOURS * 3600:
                continue  # this slot already got its upload
            upload_at = max(s, now)
            elapsed_at_upload = max((upload_at - published_at).total_seconds() / 3600.0, 0.0)
            spacing = gate.evaluate_upload_spacing(elapsed_at_upload, min_spacing_hours, max_inline_wait_hours)
            if not spacing["can_upload"] and not spacing["requires_spacing_sleep"]:
                continue  # spacing gate hard-blocks this slot; try the next one
            if strict:
                end = s + timedelta(minutes=tolerance_min)
                if (end - published_at).total_seconds() / 3600.0 < min_spacing_hours:
                    continue  # strict: the spacing wait would end after the slot window
        target = s
        break

    base = {
        "elapsed_hours": round(max((now - published_at).total_seconds() / 3600.0, 0.0), 2) if published_at else None,
        "last_video_id": last_id,
        "slot_at": upload_slot.fmt_utc(target),
        "slot_local": target.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z"),
    }
    spacing_note = spacing["recommendation"] if spacing else "no prior successful upload found"
    release = target - timedelta(minutes=lead_min)
    wait = (release - now).total_seconds()
    if wait <= 0:
        return {**base, "proceed": True, "sleep_seconds": 0,
                "reason": f"🕕 Slot {base['slot_local']}: render released (lead {lead_min} min); "
                          f"upload held until the slot. Spacing at upload: {spacing_note}"}
    if wait <= max_inline_wait_hours * 3600:
        return {**base, "proceed": True, "sleep_seconds": min(int(wait) + 1, HARD_SLEEP_CAP_SECONDS),
                "reason": f"🕕 Slot {base['slot_local']}: waiting {int(wait) // 60} min to release the render "
                          f"{lead_min} min before the slot. Spacing at upload: {spacing_note}"}
    return {**base, "proceed": False, "sleep_seconds": 0, "remaining_seconds": int(wait),
            "due_at": upload_slot.fmt_utc(release),
            "reason": f"🕕 Next slot {base['slot_local']}; render release at {upload_slot.fmt_utc(release)}. "
                      f"Spacing at upload: {spacing_note}"}


def main() -> int:
    bypass = (
        os.environ.get("PREFLIGHT_BYPASS", "").strip().lower() in {"1", "true", "yes"}
        or "--bypass" in sys.argv
    )

    if bypass:
        result = {"proceed": True, "sleep_seconds": 0, "elapsed_hours": None,
                  "last_video_id": None,
                  "reason": "PREFLIGHT_BYPASS set (manual dispatch) — spacing gate bypassed"}
    else:
        try:
            on = {"1", "true", "yes", "on"}
            strict = os.environ.get("UPLOAD_SLOT_STRICT", "").strip().lower() in on
            use_slot = strict or os.environ.get("UPLOAD_SLOT", "").strip().lower() in on
            result = decide_slot(strict=strict) if use_slot else decide()
        except Exception as exc:  # belt-and-braces fail-open
            result = {"proceed": True, "sleep_seconds": 0, "elapsed_hours": None,
                      "last_video_id": None, "reason": f"fail-open: unexpected gate error ({exc})"}

    if result["proceed"] and result["sleep_seconds"] > 0:
        print(f"⏱️ Inline spacing sleep: {result['sleep_seconds'] // 60}m "
              f"{result['sleep_seconds'] % 60}s (within "
              f"{DEFAULT_MAX_INLINE_WAIT_HOURS * 60:.0f}-min inline window)")
        time.sleep(result["sleep_seconds"])

    icon = "✅ PROCEED" if result["proceed"] else "🛑 SKIP"
    print(f"{icon} | elapsed={result['elapsed_hours']}h | last_upload={result['last_video_id']}")
    if not result["proceed"] and result.get("due_at"):
        print(f"⏰ Next upload due at {result['due_at']} ({result['remaining_seconds']}s from now)")
    if result.get("slot_at"):
        print(f"🕕 Upload slot: {result['slot_local']} ({result['slot_at']})")
    print(result["reason"])

    out_file = os.environ.get("GITHUB_OUTPUT")
    if out_file:
        with open(out_file, "a", encoding="utf-8") as f:
            f.write(f"proceed={'true' if result['proceed'] else 'false'}\n")
            f.write(f"sleep_seconds={result['sleep_seconds']}\n")
            f.write(f"remaining_seconds={result.get('remaining_seconds', 0)}\n")
            f.write(f"due_at={result.get('due_at', '')}\n")
            f.write(f"slot_at={result.get('slot_at', '')}\n")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### 🕯️ 24-Hour Spacing Pre-flight\n\n"
                    f"{icon} — elapsed **{result['elapsed_hours']}h** since last upload "
                    f"(`{result['last_video_id']}`)\n\n> {result['reason']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
