"""Upload out/meta.json's Short through the same protection layers as main / auto-clipper:
   Layer 0 (24 h spacing), Layer 1 (early momentum >= 2k views in 24 h), Layer 2 (velocity >= 2.5k views/h),
   plus block detection: a blocked upload is deleted, remediated and retried.
   With UPLOAD_SLOT on (scheduled / timer runs) the finished render is first held until the
   daily slot (6:00 PM America/New_York), then goes through the same layers.
   A manual dispatch with slot_run=true runs the same slot path and adds UPLOAD_SLOT_STRICT:
   it never uploads outside slot +/- SLOT_TOLERANCE_MIN (a late render is held back, not uploaded)."""
import json, os, sys, re, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from publishers.youtube_publisher import upload_video_with_block_retry
from publishers.candle_gate import CandleGate
from publishers import upload_slot

SLOT_MIN_SPACING_HOURS = 23.75  # same Layer 0 threshold as preflight_gate.py


def slot_enabled() -> bool:
    return os.environ.get('UPLOAD_SLOT', '').strip().lower() in {'1', 'true', 'yes', 'on'}


def slot_strict() -> bool:
    return os.environ.get('UPLOAD_SLOT_STRICT', '').strip().lower() in {'1', 'true', 'yes', 'on'}


def strict_slot_check(slot_at: str, now=None) -> dict:
    """Strict slot run (slot_run dispatch): upload only inside slot +/- tolerance.
    Returns {'ok': bool, 'deadline': datetime, 'reason': str}."""
    now = now or datetime.now(timezone.utc)
    slot = upload_slot.parse_utc(slot_at)
    deadline = slot + timedelta(minutes=upload_slot.SLOT_TOLERANCE_MIN)
    if upload_slot.in_window(now, slot):
        return {'ok': True, 'deadline': deadline, 'reason': 'inside the slot window'}
    side = 'after' if now > slot else 'before'
    return {'ok': False, 'deadline': deadline,
            'reason': f'{abs((now - slot).total_seconds()) / 60:.0f} min {side} the slot {upload_slot.fmt_utc(slot)} '
                      f'(window +/- {upload_slot.SLOT_TOLERANCE_MIN} min); strict slot run does not upload off-slot'}


def hold_until_slot(now=None, sleep=time.sleep, slot_at=None) -> dict:
    """Wait until the daily slot the preflight targeted (UPLOAD_SLOT_AT), or the
    upcoming slot if it is missing. Never holds longer than SLOT_MAX_HOLD_MIN.
    Does not decide whether to upload: the candle gate does that right after."""
    now = now or datetime.now(timezone.utc)
    raw = slot_at if slot_at is not None else os.environ.get('UPLOAD_SLOT_AT', '')
    try:
        slot = upload_slot.parse_utc(raw) if raw else upload_slot.upcoming_slot(now)
    except Exception:
        slot = upload_slot.upcoming_slot(now)
    wait = upload_slot.hold_seconds(now, slot)
    if wait:
        print(f'🕕 Holding the upload {wait // 60}m {wait % 60}s until the slot {upload_slot.fmt_utc(slot)}')
        sleep(wait)
    late_min = ((now if not wait else slot) - slot).total_seconds() / 60.0
    if late_min > upload_slot.SLOT_TOLERANCE_MIN:
        print(f'⚠️ Render finished {late_min:.0f} min after the slot {upload_slot.fmt_utc(slot)}; uploading now to keep the daily cadence')
    return {'slot_at': upload_slot.fmt_utc(slot), 'held_seconds': wait, 'late_min': round(max(late_min, 0.0), 1)}


def strip_anime_names(text: str) -> str:
    patterns = [
        r"demon\s*slayer[:\s]*kimetsu\s*no\s*yaiba",
        r"demon\s*slayer",
        r"kimetsu\s*no\s*yaiba",
        r"jujutsu\s*kaisen",
        r"\bjjk\b",
        r"#demonslayer\w*",
        r"#jujutsukaisen\w*",
        r"#jjk\b",
    ]
    cleaned = text
    for pat in patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"#(?=\s|$)", "", cleaned)
    return re.sub(r"[ \t]+", " ", cleaned).strip()


if __name__ == '__main__':
    meta = json.load(open('out/meta.json'))
    privacy = os.environ.get('PRIVACY_STATUS', 'public').strip().lower()
    if privacy not in ('public', 'private', 'unlisted'):
        privacy = 'public'

    raw_title = strip_anime_names(meta.get('title', ''))
    clean_no_tag = re.sub(r'#shorts', '', raw_title, flags=re.IGNORECASE).strip()
    if not clean_no_tag:
        title = 'This fight goes crazy 😳 #shorts'
    else:
        title = f"{clean_no_tag} #shorts"

    desc = strip_anime_names(meta.get('description', ''))
    tags = [t for t in meta.get('tags', []) if t.lower() not in (
        'demonslayer', 'demonslayerkimetsunoyaiba', 'jujutsukaisen', 'jjk'
    )]

    gate = None
    deadline = None
    if privacy == 'public' and (slot_enabled() or slot_strict()):
        held = hold_until_slot()
        gate = CandleGate(min_spacing_hours=SLOT_MIN_SPACING_HOURS)
        if slot_strict():
            chk = strict_slot_check(held['slot_at'])
            if not chk['ok']:
                print(f"🛑 {chk['reason']}")
                print(json.dumps({'status': 'deferred_off_slot', 'reason': chk['reason']}, indent=1))
                sys.exit(0)
            deadline = chk['deadline']

    res = upload_video_with_block_retry(Path(meta['file']), title, desc, tags,
                                        privacy_status=privacy, gate_check=(privacy == 'public'),
                                        candle_gate=gate, upload_deadline=deadline)
    print(json.dumps(res, indent=1, default=str))
    if res.get('status') == 'error':
        sys.exit(1)
    if str(res.get('status', '')).startswith('deferred'):
        # held back by Layer 1/2: give this style its turn again next run
        hp = Path('edit/history.json'); h = json.load(open(hp))
        if h.get('styles'):
            h['styles'].pop()
            json.dump(h, open(hp, 'w'), indent=1)
        print('upload deferred by the candle gate; style will be retried next run')
