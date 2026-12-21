"""Automatic AMV builder: picks a song and episodes it hasn't used, finds the best fight shots
itself, reads the song's beats and cuts a new edit with the same rhythm and effects as the
hand-made Gojo AMV.  Writes edit plan files into ./work and the final mp4 into ../out.

Steps
  1. choose character, song, 3 episodes (least used first, from history.json)
  2. download episodes from Drive (pinned ids in episodes.json)
  3. scan each episode at low res: cut detection, motion, contrast -> shot list with scores
  4. drop shots repeated across episodes (openings / recaps) and shots used before
  5. beat-track the song, find the drop, choose the 60 s window so the drop lands on beat 17
  6. fill the Gojo AMV beat template (template.txt) with shots: calm wide/close shots before
     the drop, highest-impact shots on the drops, the rest in story order
  7. render each shot with pro_fx, join, add the song, update history.json
"""
import json, os, random, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
import math
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pro_fx import build_shot_fx, pair_transitions, default_transition_pattern, strip_reset_fx
from drive_index import library
import action_check
import drive_range

W, H, FPS = int(os.environ.get('W', 1080)), int(os.environ.get('H', 1080)), 30   # 1:1 square
PICK = (os.environ.get('PICK') or os.environ.get('CHARACTER') or 'auto').strip().lower()
SONG = (os.environ.get('SONG') or os.environ.get('BGM') or '').strip().lower()
SEED = int(os.environ.get('SEED', time.time()))
TEMPLATE_BEATS = 130            # length of the edit in beats (60 s at 130 BPM)
DROP_BEAT = 17                  # first drop, same as the Gojo AMV
START_BEAT = int(os.environ.get('START_BEAT', 0))     # convo shorts start the edit a few beats before the drop
MAX_SECONDS = float(os.environ.get('MAX_SECONDS', 60))
FORCE_EPS = [e for e in os.environ.get('FORCE_EPS', '').split(',') if e]
INCLUDE = os.environ.get('INCLUDE', '')                 # ep|s|e: only shots from this scene (same characters)
EXCLUDE = [x.rsplit('|', 2) for x in os.environ.get('EXCLUDE', '').split(';') if x]   # ep|s|e already used
OUT_NAME = os.environ.get('OUT_NAME', '')
# AMV_STYLE=drop (set by convo.py): the edit starts ON the drop (beat 17), one cut per beat, only the topic
# character's combat / awakening shots with impact >= the 85th percentile, Gojo v2 FX on every cut.
DROP_STYLE = os.environ.get('AMV_STYLE', '') == 'drop'
# PRO_CUT=1 (default): edit like a human AMV editor - cut on the action (the shot's hit lands on the beat), reframe the
# 9:16 window on the action, speed-ramp into the big hits, hard cuts by default with effects only on musical accents
# (drop, phrase starts, the loudest hits), shot flow (no two look-alike shots back to back) and a loopable ending.
PRO_CUT = os.environ.get('PRO_CUT', '1') == '1'
# REF_STYLE=animex (default with PRO_CUT): modelled on top AMV Shorts (ANIMEX1I, studied 2026-12-01): fast cuts up front
# (~0.4-0.9 s) that slow into longer holds (1-2 s) and a final image held ~2 s that blows out to white; hard cuts only
# (no whips or zoom-throughs), white flashes on the big hits instead of added shake, slow push-ins on the holds, a
# bloom/halation grade with deep blacks and rich colour, no grain. REF_STYLE=off keeps the v1 pro cut.
REF = PRO_CUT and os.environ.get('REF_STYLE', 'animex') == 'animex'
# shots the drop edit really needs: ~0.8 cuts per beat at ~140 BPM (bar-grouped cuts), not a fixed 60
DROP_NEED = int(os.environ.get('DROP_MIN_SHOTS', 60))                # main's count: many distinct scenes
IMPACT_PCT = float(os.environ.get('IMPACT_PCT', 85))
SCAN_W, SCAN_H, SCAN_FPS = 64, 36, 12
rng = random.Random(SEED)
os.chdir(HERE)
os.makedirs('src', exist_ok=True); os.makedirs('work', exist_ok=True)
EPISODES, LIB_SRC = library()                                     # every episode currently in the Drive folder
CHARS = json.load(open('characters.json'))
HIST_PATH = 'history.json'
hist = json.load(open(HIST_PATH)) if os.path.exists(HIST_PATH) else {}
hist.setdefault('songs', {}); hist.setdefault('episodes', {}); hist.setdefault('shots', []); hist.setdefault('runs', [])
hist.setdefault('series', {})


def _k(code):                                                         # old JJK-only keys -> series:key
    return f'jujutsu-kaisen:{code}' if code[:1] == 'S' and ':' not in code else code


hist['episodes'] = {_k(k): v for k, v in hist['episodes'].items()}
hist['openings2'] = {_k(k): v for k, v in hist.get('openings2', {}).items()}
hist.pop('openings', None)
for u in hist['shots']:
    u['ep'] = _k(u['ep'])
for r in hist['runs']:
    if r.get('episodes'):
        r['episodes'] = [_k(e) for e in r['episodes']]
    r.setdefault('series', EPISODES.get(r['episodes'][0], {}).get('series', 'jujutsu-kaisen') if r.get('episodes') else '')
if not hist['series']:
    for r in hist['runs']:
        hist['series'][r['series']] = hist['series'].get(r['series'], 0) + 1
CHARS = {c: [_k(e) for e in v] for c, v in CHARS.items()}


def sh(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise RuntimeError(' '.join(cmd[:6]) + '\n' + r.stderr[-1500:])
    return r.stdout


PERF = hist.get('perf', {}) if isinstance(hist.get('perf'), dict) else {}
PERF_W = float(os.environ.get('PERF_WEIGHT', 1.5))                # how many "uses" a top performer is worth (learn.py)


def least_used(options, counts, k, perf=None):
    opts = list(options); rng.shuffle(opts)
    perf = perf or {}
    opts.sort(key=lambda o: counts.get(o, 0) - PERF_W * float(perf.get(o, 0) or 0))   # least used, nudged toward what viewers watched
    return opts[:k]


# ---------------------------------------------------------------- 1. choices
series_all = sorted({v['series'] for v in EPISODES.values()})
first_listing = 'known' not in hist
known = set(hist.get('known', []))
new_eps = [] if first_listing else sorted(k for k in EPISODES if k not in known)
print(f'library ({LIB_SRC}):', ', '.join(f"{s} {sum(v['series'] == s for v in EPISODES.values())}" for s in series_all), flush=True)
if new_eps:
    print('new in Drive since last run:', new_eps, flush=True)

songs = sorted(f[:-4] for f in os.listdir('music') if f.endswith('.mp3'))
if SONG and SONG != 'auto':
    match_song = [s for s in songs if s.lower() == SONG or SONG in s.lower() or s.lower().startswith(SONG)]
    song = match_song[0] if match_song else (least_used(songs, hist['songs'], 1, PERF.get('song'))[0])
else:
    _song_pool = [s for s in songs if s != hist.get('last_song')] if len(songs) > 1 else songs   # new edit every time: never the previous song back-to-back
    song = least_used(_song_pool, hist['songs'], 1, PERF.get('song'))[0]
    if PERF.get('song'):
        print('song pick weighted by past performance:', {k: round(v, 2) for k, v in PERF['song'].items()}, flush=True)
if FORCE_EPS:
    eps = list(FORCE_EPS); series = EPISODES[eps[0]]['series']; title = series
elif PICK in CHARS:                                                     # a character: its fight episodes
    title = PICK
    eps = least_used([e for e in CHARS[PICK] if e in EPISODES], hist['episodes'], 3)
    series = EPISODES[eps[0]]['series']
else:
    match = [s for s in series_all if PICK != 'auto' and (s == PICK or s.startswith(PICK) or PICK in s)]
    if match:
        series = match[0]
    elif new_eps:                                                     # something new was added: use it first
        series = EPISODES[new_eps[0]]['series']
    else:                                                             # rotate between the anime in the folder
        series = least_used(series_all, hist['series'], 1)[0]
    title = series
    pool_eps = [k for k, v in EPISODES.items() if v['series'] == series]
    fresh = [e for e in new_eps if e in pool_eps][:3]
    eps = fresh + least_used([e for e in pool_eps if e not in fresh], hist['episodes'], 3 - len(fresh))
if not eps:
    sys.exit(f'no episodes for {PICK}')
eps.sort()
print('pick', PICK, '| anime', series, '| song', song, '| episodes', eps, '| seed', SEED, flush=True)
SRC = lambda code: 'src/' + code.replace(':', '__') + '.mp4'


# ---------------------------------------------------------------- 2. download
def fetch(code):
    dst = SRC(code)
    if os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
        return dst
    if drive_range.download_file(EPISODES[code].get('drive_id', ''), EPISODES[code].get('name', ''), dst):
        return dst                                      # authenticated rclone download (no public quota)
    for _ in range(3):
        r = subprocess.run([sys.executable, '-m', 'gdown', EPISODES[code]['drive_id'], '-O', dst, '-q'])
        if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
            return dst
    raise SystemExit(f'download failed {code}')


with ThreadPoolExecutor(3) as ex:
    list(ex.map(fetch, eps))


# ---------------------------------------------------------------- 3. scan episodes
def duration(p):
    return float(sh(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', p]))


BLACK_MEAN, BLACK_P90 = 14.0, 30.0                                    # per frame, 0-255 luma at scan size
DARK_MEAN = float(os.environ.get('DARK_MEAN', 24)); DARK_P90 = float(os.environ.get('DARK_P90', 36))   # night fights sit at
                                                                     # ~19-34 / 40-60 and stay; corridor 10-21 / 18-33, title card 4 / 0 go
DARK_SHARE = float(os.environ.get('DARK_SHARE', 0.4))


def scan(code):
    p = SRC(code)
    raw = sh_bytes(['ffmpeg', '-nostdin', '-v', 'error', '-i', p, '-vf',
                    f'fps={SCAN_FPS},scale={SCAN_W}:{SCAN_H}:flags=area,format=rgb24', '-f', 'rawvideo', '-'])
    fr = np.frombuffer(raw, np.uint8).reshape(-1, SCAN_H, SCAN_W, 3).astype(np.float32)
    gray = fr.mean(axis=3)
    sat = fr.max(axis=3) - fr.min(axis=3)
    diff = np.abs(np.diff(gray, axis=0)).mean(axis=(1, 2))          # frame-to-frame change
    diff = np.concatenate([[0], diff])
    # cut = change far above the local level
    med = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(diff, 12, mode='edge'), 25), axis=1)[:len(diff)]
    cuts = [0] + [i for i in range(1, len(diff)) if diff[i] > max(18, 4 * med[i])] + [len(diff)]
    dur = len(diff) / SCAN_FPS
    lo, hi = 25.0, dur - 140.0                                        # skip cold-open title + ED/preview
    flat = gray.reshape(len(gray), -1)
    f_mean, f_p90 = flat.mean(axis=1), np.percentile(flat, 90, axis=1)
    black = (f_mean < BLACK_MEAN) & (f_p90 < BLACK_P90)               # truly black (fade to / from black)
    dark = (f_mean < DARK_MEAN) & (f_p90 < DARK_P90)                 # too dark to read (corridor, glint on black, title card)
    shots, sigs = [], []
    n_dark = 0
    for a, b in zip(cuts[:-1], cuts[1:]):
        s, e = a / SCAN_FPS, b / SCAN_FPS
        if b - a >= 3:
            sigs.append((s, gray[(a + b) // 2].reshape(9, 4, 16, 4).mean(axis=(1, 3)).ravel()))
        while a < b and black[a]:                                     # a fade: drop only the truly black frames, keep the shot
            a += 1
        while b > a and black[b - 1]:
            b -= 1
        a0, b0 = a, b                                                 # dark head / tail (title card, corridor) cut off too
        while a < b and dark[a]:
            a += 1
        while b > a and dark[b - 1]:
            b -= 1
        if b - a < 6:                                                 # nothing readable left
            a, b = a0, b0
        if b - a < 3:
            continue
        s, e = a / SCAN_FPS, b / SCAN_FPS
        if e - s < 0.45 or s < lo or e > hi:
            continue
        if dark[a:b].mean() > DARK_SHARE:                             # mostly dark: mean AND bright end both low
            n_dark += 1
            continue
        seg = slice(a + 1, b)
        inner = diff[seg] if b - a > 2 else diff[a:b]
        g = gray[a:b]
        bright, contrast = float(g.mean()), float(g.std(axis=(1, 2)).mean())
        if bright < 18 or contrast < 12:                              # black / flat frames
            continue
        mid = gray[(a + b) // 2]
        thumb = mid.reshape(9, 4, 16, 4).mean(axis=(1, 3))
        _pk = (a + 1 + int(np.argmax(inner))) / SCAN_FPS if b - a > 2 else (s + e) / 2   # the hit: biggest change in the shot
        shots.append(dict(ep=code, s=round(s + 0.04, 3), e=round(e - 0.04, 3), pk_t=round(_pk, 3),
                          motion=float(np.mean(inner)), peak=float(np.percentile(inner, 90)),
                          contrast=contrast, sat=float(sat[a:b].mean()), bright=bright,
                          thumb=thumb.round(1).tolist()))
    print(code, 'shots', len(shots), f'({n_dark} mostly-dark shots dropped)', flush=True)
    return code, shots, sigs


def sh_bytes(cmd):
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-1500:].decode(errors='ignore'))
    return r.stdout


# opening song: each opening is shared by a run of episodes, so a sibling episode shows where it is
def op_group(code):
    v = EPISODES[code]; se, ep = v['season'], v['ep']
    if v['series'] == 'jujutsu-kaisen' and se == 2:
        part = 0 if ep <= 5 else 1
    else:
        part = (ep - 1) // 13                                        # a new opening roughly every cour
    return (v['series'], se, part)


hist.setdefault('openings2', {})
refs = []
for e in eps:
    if e in hist['openings2'] or any(op_group(o) == op_group(e) and o != e for o in eps + refs):
        continue
    sib = sorted((o for o in EPISODES if op_group(o) == op_group(e) and o not in eps),
                 key=lambda o: abs(EPISODES[o]['ep'] - EPISODES[e]['ep']))
    if sib:
        refs.append(sib[0])
if refs:
    print('reference episodes for opening detection', refs, flush=True)
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(fetch, refs))
with ThreadPoolExecutor(3) as ex:
    scans = list(ex.map(scan, eps + refs))
allshots = sum((sh_ for c, sh_, _ in scans if c in eps), [])
allshots = [s for s in allshots if not any(s['ep'] == ep and s['e'] > float(a) - 2 and s['s'] < float(b) + 2 for ep, a, b in EXCLUDE)]
CREDITS = [x.rsplit('|', 2) for x in os.environ.get('CREDITS', '').split(';') if x]   # openings / endings / recaps: never used
allshots = [s for s in allshots if not any(s['ep'] == ep and s['e'] > float(a) - 1 and s['s'] < float(b) + 1 for ep, a, b in CREDITS)]


def _mark_openings_and_dups(shots_list, scan_results, target_eps):
    sigs_ = {c: sg for c, _, sg in scan_results}
    for c in target_eps:
        if c in hist['openings2'] or c not in sigs_:
            continue
        hits = []
        for t, v in sigs_[c]:
            for o, sg in sigs_.items():
                if o == c or op_group(o) != op_group(c):
                    continue
                if sg and min(np.abs(v - w).mean() for _, w in sg) < 5:
                    hits.append(t)
                    break
        win = []
        hits.sort()
        grp = []
        for h in hits + [1e9]:
            if grp and h - grp[-1] > 20:
                if len(grp) >= 5:
                    win.append([round(grp[0] - 4, 1), round(grp[-1] + 5, 1)])
                grp = []
            grp.append(h)
        hist['openings2'][c] = win
        print(c, 'opening', win, flush=True)
    for s in shots_list:
        w = hist['openings2'].get(s['ep']) or []
        if w and not isinstance(w[0], list):
            w = [w]
        s['op'] = any(a <= s['s'] <= b for a, b in w)
    if not shots_list:
        return shots_list
    th = np.array([s['thumb'] for s in shots_list]).reshape(len(shots_list), -1)
    dup_ = np.array([s['op'] for s in shots_list], dtype=bool)
    eps_arr = np.array([s['ep'] for s in shots_list])
    for i in range(len(shots_list)):
        if dup_[i]:
            continue
        other = eps_arr != eps_arr[i]
        if other.any():
            d = np.abs(th - th[i]).mean(axis=1)
            if np.any((d < 6) & other):
                dup_[i] = True
    return [s for k, s in enumerate(shots_list) if not dup_[k]]


def _score_and_filter_cards(shots_list):
    action_check.score_shots(shots_list, SRC, log=print)
    kept = [s for s in shots_list if not s.get('card')]
    n_cards = len(shots_list) - len(kept)
    if n_cards:
        print(f'action_check: dropped {n_cards} card/text/logo shots (< {action_check.card_max():.2f})', flush=True)
    by_ep = {}
    for s in kept:
        by_ep.setdefault(s['ep'], []).append(s)
    ep_p70, ep_p80 = {}, {}
    for ep_k, sh_ in by_ep.items():
        vals = [s['act'] for s in sh_]
        ep_p70[ep_k] = float(np.percentile(vals, 70))
        ep_p80[ep_k] = float(np.percentile(vals, 80))
        for s in sh_:
            s['ep_act_p70'] = ep_p70[ep_k]
            s['ep_act_p80'] = ep_p80[ep_k]
    return kept, ep_p70, ep_p80


def _better_half_act(shots_sub):
    if not shots_sub:
        return -1.0
    sa = sorted(s['act'] for s in shots_sub)
    return float(np.mean(sa[len(sa) // 2:]))


def _series_auto_windows(series_slug, exclude_ep=None):
    out = {}
    try:
        fw = json.load(open('fight_windows.json'))
    except Exception:
        return out
    sources = []
    for k_, v_ in fw.items():
        if k_.startswith('_'):
            continue
        if isinstance(v_, dict):
            sources.append(v_)
    for k_, v_ in (fw.get('_auto') or {}).items():
        if isinstance(v_, dict):
            sources.append({e_: d_.get('windows') or [] for e_, d_ in v_.items() if isinstance(d_, dict)})
    for src_d in sources:
        for e_, ws_ in src_d.items():
            ec = _k(e_)
            if not ec.startswith(series_slug + ':') or ec == exclude_ep:
                continue
            for w_ in ws_ or []:
                if isinstance(w_, (list, tuple)) and len(w_) >= 2:
                    out.setdefault(ec, []).append((float(w_[0]), float(w_[1])))
    for ec in list(out):
        merged = []
        for a, b in sorted(out[ec]):
            if merged and a <= merged[-1][1] + 5:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        out[ec] = merged
    return out


allshots = _mark_openings_and_dups(allshots, scans, eps)
allshots, ep_act_p70, ep_act_p80 = _score_and_filter_cards(allshots)
ep_all = list(allshots)

CHAR_NAME = os.environ.get('CHAR_NAME', '')
CHAR_LOCK = os.environ.get('CHAR_LOCK', '') == '1'                          # strict character focus: 3-frame identity, bigger pool, no motion-only fallback
CHAR_REL_MIN_STRICT = float(os.environ.get('CHAR_REL_MIN_STRICT', 0.08))    # wider rival margin required under lock
BEAT_FIX = os.environ.get('BEAT_FIX', '') == '1'                             # test: no per-beat zoom pump, no slice-to-slice bounce
ACTION_GAP = float(os.environ.get('ACTION_GAP', 0.015))
FIGHT_WIN_MIN_ACT = float(os.environ.get('FIGHT_WIN_MIN_ACT', 0.045))
ACTION_WEIGHT = float(os.environ.get('ACTION_WEIGHT', 0.85))
HERO_WEIGHT = float(os.environ.get('HERO_WEIGHT', 0.75))
FALLBACK_EPS = [e for e in os.environ.get('FALLBACK_EPS', '').split(',') if e and e in EPISODES]
FALLBACK_CHAR_NAME = os.environ.get('FALLBACK_CHAR_NAME', '').strip()
FALLBACK_CHAR_SLUG = os.environ.get('FALLBACK_CHAR_SLUG', '').strip()
FALLBACK_AUTO_WINS = {}

def _load_fallback_ep_shots(fb_eps: list[str]) -> list[dict]:
    """Fetch, scan, and score fallback action episodes excluding EXCLUDE/CREDITS windows."""
    fb_refs = []
    for e in fb_eps:
        if e in hist['openings2'] or any(op_group(o) == op_group(e) and o != e for o in fb_eps + fb_refs):
            continue
        sib = sorted((o for o in EPISODES if op_group(o) == op_group(e) and o not in fb_eps),
                     key=lambda o: abs(EPISODES[o]['ep'] - EPISODES[e]['ep']))
        if sib:
            fb_refs.append(sib[0])
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(fetch, fb_eps + fb_refs))
        fb_scans = list(ex.map(scan, fb_eps + fb_refs))
    fb_shots = sum((sh_ for c, sh_, _ in fb_scans if c in fb_eps), [])
    fb_shots = [s for s in fb_shots if not any(s['ep'] == ep and s['e'] > float(a) - 2 and s['s'] < float(b) + 2 for ep, a, b in EXCLUDE)]
    fb_shots = [s for s in fb_shots if not any(s['ep'] == ep and s['e'] > float(a) - 1 and s['s'] < float(b) + 1 for ep, a, b in CREDITS)]
    return _mark_openings_and_dups(fb_shots, fb_scans, fb_eps)


_best_win_bounds = None
if INCLUDE and action_check.is_enabled():
    iep, ia, ib = INCLUDE.rsplit('|', 2)
    ia, ib = float(ia), float(ib)
    ep_shots = [s for s in allshots if s['ep'] == iep]
    talk_win_shots = [s for s in ep_shots if s['e'] >= ia - 60 and s['s'] <= ib + 60]
    talk_act = _better_half_act(talk_win_shots)
    _talk_clean = sum(
        not s.get('ban_drop') and s.get('act', 0.0) >= max(ep_act_p70.get(iep, 0.0), float(os.environ.get('GATE_ACT_MIN', 0.025)))
        for s in talk_win_shots
    )
    best_win = None
    if ep_shots:
        s_min = int(min(s['s'] for s in ep_shots))
        s_max = int(max(s['e'] for s in ep_shots))
        for w0 in range(s_min, max(s_min + 1, s_max - 119), 10):
            ws = [s for s in ep_shots if s['s'] >= w0 and s['e'] <= w0 + 120]
            if len(ws) >= 12:
                bh = _better_half_act(ws)
                if best_win is None or bh > best_win[0]:
                    best_win = (bh, w0, w0 + 120, ws)
    if best_win is not None:
        _best_win_bounds = (float(best_win[1]), float(best_win[2]))
    bw_score = best_win[0] if best_win else -1.0
    bw_p70_cnt = sum(s['act'] > ep_act_p70.get(iep, 0.0) for s in (best_win[3] if best_win else []))
    has_real_fight = (
        (best_win is not None and bw_score >= FIGHT_WIN_MIN_ACT and bw_p70_cnt >= 6)
        or (talk_act >= FIGHT_WIN_MIN_ACT and sum(s['act'] > ep_act_p70.get(iep, 0.0) for s in talk_win_shots) >= 6)
    )
    if not has_real_fight:
        print(
            f'same-fight guard: {iep} has no real fight window '
            f'(talk+/-60s act={talk_act:+.4f}, best 120s act={bw_score:+.4f} < {FIGHT_WIN_MIN_ACT:.3f}) -> falling back',
            flush=True,
        )
        fb_eps = [e for e in FALLBACK_EPS if e != iep][:4]
        if not fb_eps:
            FALLBACK_AUTO_WINS = _series_auto_windows(series, exclude_ep=iep)
            fb_eps = sorted(FALLBACK_AUTO_WINS)[:4]
        if not fb_eps:
            fb_eps = [k for k, v in EPISODES.items() if v['series'] == series and k != iep][:3]
        if fb_eps:
            eps = fb_eps
            fb_shots = _load_fallback_ep_shots(eps)
            allshots, ep_act_p70, ep_act_p80 = _score_and_filter_cards(fb_shots)
            ep_all = list(allshots)
            INCLUDE = ''
            if FALLBACK_CHAR_NAME:
                CHAR_NAME = FALLBACK_CHAR_NAME
                os.environ['CHAR_SLUG'] = FALLBACK_CHAR_SLUG
                print(f'same-fight fallback -> topic character {CHAR_NAME} episodes {eps}', flush=True)
            else:
                if not FALLBACK_AUTO_WINS:
                    FALLBACK_AUTO_WINS = _series_auto_windows(series, exclude_ep=iep)
                print(f'same-fight fallback -> series auto fight windows {sorted(FALLBACK_AUTO_WINS) or eps}', flush=True)
    elif best_win is not None and (
        bw_score > talk_act + ACTION_GAP
        or (bw_score > talk_act and bw_score >= FIGHT_WIN_MIN_ACT and _talk_clean < 18)
    ):
        _, bw0, bw1, _ = best_win
        print(
            f'same-fight guard: {iep} best 120s window {bw0}-{bw1}s (act={bw_score:+.4f}) beats '
            f'talk+/-60s (act={talk_act:+.4f}, clean={_talk_clean}) -> using {bw0}-{bw1}s',
            flush=True,
        )
        INCLUDE = f'{iep}|{bw0:.1f}|{bw1:.1f}'
    else:
        print(
            f'same-fight guard: keeping talk window {iep} {ia:.0f}-{ib:.0f}s '
            f'(talk act={talk_act:+.4f}, clean={_talk_clean}, best 120s act={bw_score:+.4f})',
            flush=True,
        )

if INCLUDE:                                                           # widen around the scene only as far as needed
    iep, ia, ib = INCLUDE.rsplit('|', 2); ia, ib = float(ia), float(ib)
    if action_check.is_enabled():
        _ep_only = [s for s in allshots if s['ep'] == iep]
        scene, pad, _win_mode = action_check.expand_fight_scene(
            _ep_only, ia, ib, ep_act_p70.get(iep, -9.0),
            min_need=int(os.environ.get('INCLUDE_MIN', os.environ.get('INCLUDE_NEED', 84))),
            init_maxpad=int(os.environ.get('INCLUDE_MAXPAD', 120)),
            wide_maxpad=int(os.environ.get('INCLUDE_WIDEPAD', 210)),
            act_min=float(os.environ.get('GATE_ACT_MIN', 0.025)),
            best_win_bounds=_best_win_bounds,
        )
        print(f'scene shots {len(scene)} ({_win_mode}, pad {pad} s) of {INCLUDE}', flush=True)
    else:
        for pad in range(0, int(os.environ.get('INCLUDE_MAXPAD', 420)) + 1, 30):
            scene = [s for s in allshots if s['ep'] == iep and s['s'] >= ia - pad and s['e'] <= ib + pad
                     and (pad == 0 or s.get('act', 0.0) > ep_act_p70.get(iep, -9.0) or (ia <= s['s'] and s['e'] <= ib))]
            if len(scene) >= int(os.environ.get('INCLUDE_NEED', 45)):
                break
        if DROP_STYLE and PRO_CUT and len(scene) < int(os.environ.get('INCLUDE_MIN', 60)):
            for pad in range(pad + 30, int(os.environ.get('INCLUDE_WIDEPAD', 210)) + 1, 30):
                scene = [s for s in allshots if s['ep'] == iep and s['s'] >= ia - pad and s['e'] <= ib + pad
                         and (s.get('act', 0.0) > ep_act_p70.get(iep, -9.0) or (ia <= s['s'] and s['e'] <= ib))]
                if len(scene) >= int(os.environ.get('INCLUDE_MIN', 60)):
                    break
        print('scene shots', len(scene), 'within', pad, 's of', INCLUDE, flush=True)
    allshots = scene

# ---------------------------------------------------------------- 4. filter used shots
used = {(u['ep'], round(u['s'])) for u in hist['shots']}
pool = [s for s in allshots if not any((s['ep'], round(s['s']) + o) in used for o in (-2, -1, 0, 1, 2))]
if len(pool) < 90 or INCLUDE:                                                    # history too tight: allow reuse
    pool = list(allshots)
elif DROP_STYLE and (os.environ.get('CHAR_SLUG') or CHAR_NAME):       # a character's fights are finite: earlier runs must not
    fresh_ids = {id(s) for s in pool}                                # eat them up (the pool shrank to 10 Gojo shots), so used
    pool = list(allshots)                                             # shots come back, ranked a little below fresh ones
    for s in pool:
        s['reused'] = id(s) not in fresh_ids
    print(f'drop style: {sum(s["reused"] for s in pool)} shots used by earlier runs allowed back (ranked below fresh ones)', flush=True)
print('pool', len(pool), 'of', len(allshots), flush=True)


def z(v):
    v = np.asarray(v, float); return (v - v.mean()) / (v.std() + 1e-6)


def _score_pool_impact(target_pool):
    if not target_pool:
        return
    M, P_, C, S, B = (z([s[k] for s in target_pool]) for k in ('motion', 'peak', 'contrast', 'sat', 'bright'))
    Az_pool = z([s.get('act', 0.0) for s in target_pool]) if action_check.is_enabled() else np.zeros(len(target_pool))
    Az_min_pool = z([s.get('act_min', s.get('act', 0.0)) for s in target_pool]) if action_check.is_enabled() else np.zeros(len(target_pool))
    Hz_pool = z([s.get('hero', 0.0) for s in target_pool]) if action_check.is_enabled() else np.zeros(len(target_pool))
    _cmax_imp = action_check.card_max()
    for i, s in enumerate(target_pool):
        s['impact'] = float(
            0.40 * M[i] + 0.35 * P_[i] + 0.20 * C[i] + 0.25 * S[i] + 0.05 * min(B[i], 0.5)
            + ACTION_WEIGHT * Az_pool[i] + 0.25 * Az_min_pool[i] + HERO_WEIGHT * Hz_pool[i]
        )
        if action_check.is_enabled() and s.get('act_min', s.get('act', 0.0)) < _cmax_imp:
            s['impact'] -= 0.35
        if s.get('ban_drop'):
            s['impact'] -= 1.0
        s['calm'] = float(-0.6 * abs(M[i] + 0.3) + 0.4 * C[i] + 0.3 * S[i] + 0.3 * min(2.5, s['e'] - s['s']))
        if s.get('reused'):
            s['impact'] -= 0.25


_score_pool_impact(pool)
def _filter_readable_shots(cand_pool, label=''):
    """Filter out big talking heads, very dark/blurry smudges, and static calm poses cleanly."""
    if not cand_pool:
        return cand_pool
    # Re-use per-shot readability evaluation cached directly on shot dicts to avoid duplicate ffmpeg calls.
    try:
        import cv2
        _casc = cv2.CascadeClassifier('lbpcascade_animeface.xml')
        mot_hi = float(np.percentile([s['motion'] for s in cand_pool], 60))
        mot_p20 = float(np.percentile([s['motion'] for s in cand_pool], 20))
        kept, kept_strict, _q = [], [], []
        for s in sorted(cand_pool, key=lambda x_: -x_['impact'])[:120]:
            if '_read_metrics' not in s:
                raw = sh_bytes(['ffmpeg', '-nostdin', '-v', 'error', '-ss', f"{(s['s'] + s['e']) / 2:.2f}", '-i', SRC(s['ep']),
                                '-frames:v', '1', '-vf', 'scale=480:270,format=gray', '-f', 'rawvideo', '-'])
                img = np.frombuffer(raw, np.uint8).reshape(270, 480)
                faces = _casc.detectMultiScale(img, 1.1, 4, minSize=(40, 40))
                big = max((w * h for x, y, w, h in faces), default=0) / (480 * 270)
                mid_crop = img[67:202, 120:360]
                s['_read_metrics'] = (
                    float(big),
                    float(img.mean()),
                    float(cv2.Laplacian(img, cv2.CV_64F).var()),
                    float((img < 32).mean()),
                    float(mid_crop.mean()),
                    float(mid_crop.std()),
                )
            big, lum, shp, dk, c_lum, c_std = s['_read_metrics']
            if big > 0.07 and s['motion'] < mot_hi:
                continue
            _q.append((s, lum, shp, dk, c_lum, c_std))
        _sh20 = float(np.percentile([q[2] for q in _q], 20)) if _q else 0.0
        for s, lum, shp, dk, c_lum, c_std in _q:
            if lum < 38 or (shp < _sh20 and lum < 70) or (dk > 0.72 and lum < 58) or (c_lum < 34 and c_std < 20):
                continue
            kept.append(s)
            if not (s['motion'] < mot_p20 and s.get('hero', 0.0) < 0.005 and s.get('act', 0.0) < s.get('ep_act_p80', 0.04)):
                kept_strict.append(s)
        _chosen = kept_strict if len(kept_strict) >= 12 else kept
        print(f'drop style: {label}dark / soft / static dropped {len(cand_pool) - len(_chosen)} of {len(cand_pool)}', flush=True)
        return _chosen if len(_chosen) >= 8 else cand_pool
    except Exception as ex:
        print(f'{label}talking-head check skipped', ex, flush=True)
        return cand_pool


full_pool = list(pool)
if DROP_STYLE:                                                        # action only: fight-filtered first, then readable check, then impact gate
    if action_check.is_enabled():
        _act_min_g = float(os.environ.get('GATE_ACT_MIN', 0.025))
        _gate_fight = [s for s in pool if not s.get('ban_drop') and s.get('act', 0.0) >= max(s.get('ep_act_p70', -9.0), _act_min_g)]
        clean_fight = [s for s in pool if not s.get('ban_drop') and s.get('act', 0.0) > s.get('ep_act_p70', -9.0)]
        if len(_gate_fight) >= 12:
            pool = _gate_fight
            print(f'drop style: action_check kept {len(pool)} non-banned shots >= max(ep p70, {_act_min_g:.3f}) (of {len(full_pool)})', flush=True)
        elif len(clean_fight) >= 12:
            pool = clean_fight
            print(f'drop style: action_check kept {len(pool)} non-banned shots > ep p70 (of {len(full_pool)})', flush=True)
        else:
            non_ban = [s for s in pool if not s.get('ban_drop')]
            if len(non_ban) >= 8:
                pool = non_ban
    pool = _filter_readable_shots(pool, label='pre-gate ')
    if len(pool) < 28 and INCLUDE:
        _sup_eps = [e for e in FALLBACK_EPS if e not in eps][:2]
        if _sup_eps:
            print(f'drop style: only {len(pool)} readable clean shots in {eps[0]} -> topping up from {_sup_eps}', flush=True)
            _sup_raw = _load_fallback_ep_shots(_sup_eps)
            _sup_scored, _sup_p70, _sup_p80 = _score_and_filter_cards(_sup_raw)
            eps.extend(_sup_eps)
            ep_act_p70.update(_sup_p70)
            ep_act_p80.update(_sup_p80)
            ep_all.extend(_sup_scored)
            _sup_clean = [
                s for s in _sup_scored
                if not s.get('ban_drop')
                and s.get('act', 0.0) >= max(s.get('ep_act_p70', -9.0), _act_min_g)
                and s.get('act_min', s.get('act', 0.0)) >= action_check.card_max()
            ]
            _score_pool_impact(_sup_clean)
            _sup_clean = _filter_readable_shots(_sup_clean, label='sup-ep ')
            pool.extend(_sup_clean[:max(16, 36 - len(pool))])
            _score_pool_impact(pool)
    _eff_keep = min(len(pool), max(26, min(32, int(round(len(pool) * 0.78)))))
    pool, gate, _imp_mode = action_check.select_impact_pool(
        pool, IMPACT_PCT, constrained=bool(INCLUDE or len(pool) < len(full_pool)), min_keep=_eff_keep, soft_ban_floor=12,
    )
    print(f'drop style: impact gate = {gate:.3f} ({_imp_mode}), {len(pool)} of {len(full_pool)} shots pass', flush=True)

# ---------------------------------------------------------------- 4b. keep only shots where the topic character is on screen, fighting
_PROMPTS_ADDED = []


def _char_filter(pool):
    import charvis
    if DROP_STYLE and not _PROMPTS_ADDED:
        _PROMPTS_ADDED.append(1)                                                    # awakening counts as action; crowds / talking heads / idle do not
        charvis.ACTION += ['an anime character powering up with a glowing aura and crackling energy',
                           'an anime character awakening with glowing eyes and a burst of cursed energy',
                           'an anime character dashing through the air mid-attack with speed lines']
        charvis.CALM += ['a crowd of anime characters watching and reacting in shock',
                         'an anime close-up of a character talking with a still face',
                         'anime characters standing around in conversation']
    cv_ = charvis.get(CHAR_NAME, os.environ.get('CHAR_SERIES', ''))
    if CHAR_LOCK and cv_ is None:
        raise RuntimeError('CHAR_LOCK: character matcher unavailable; refusing motion-only picks')
    if CHAR_LOCK and cv_ is not None and not cv_.image_mode:
        raise RuntimeError(f'CHAR_LOCK: no picture refs for {CHAR_NAME}; refusing text-only identity')
    if cv_ is not None:
        cands = sorted(pool, key=lambda s: -s['impact'])[:int(os.environ.get('CHAR_CANDS', '900' if CHAR_LOCK else '420'))]
        if CHAR_LOCK:                                   # 5 frames per shot; 4+ must clearly be the topic (rejects part-topic shots)
            _sc3 = cv_.score([(SRC(s['ep']), s['s'] + f_ * (s['e'] - s['s'])) for s in cands for f_ in (0.1, 0.3, 0.5, 0.7, 0.9)])
            _grouped = []
            for _i, s in enumerate(cands):
                _raw = _sc3[5 * _i:5 * _i + 5]
                _g = [r for r in _raw if r]
                if len(_g) < 4:
                    continue
                s.update(char=float(np.median([r['char'] for r in _g])), action=float(np.median([r['action'] for r in _g])),
                         rel=float(np.median([r.get('rel', 0.0) for r in _g])),
                         _strict=charvis.strict_pass_n([None if r is None else r.get('rel', 0.0) for r in _raw], CHAR_REL_MIN_STRICT, 4, 4))
                _grouped.append(s)
            cands = _grouped
        else:
            sc_ = cv_.score([(SRC(s['ep']), (s['s'] + s['e']) / 2) for s in cands])
            cands = [s for s, v in zip(cands, sc_) if v]
            for s, v in zip(cands, [v for v in sc_ if v]):
                s.update(char=v['char'], action=v['action'], rel=v.get('rel', 0.0))
        if len(cands) >= 20:
            Cz, Az = z([s['char'] for s in cands]), z([s['action'] for s in cands])
            for i, s in enumerate(cands):
                s['char_z'], s['act_z'] = float(Cz[i]), float(Az[i])
            per_ep = {}
            for s in cands:
                per_ep.setdefault(s['ep'], []).append(s['char_z'])
            rel_ep = {}
            for s in cands:
                rel_ep.setdefault(s['ep'], []).append(bool(s.get('_strict')) if CHAR_LOCK else s.get('rel', 0) > -0.03)
            share = {e: float(np.mean(v)) for e, v in rel_ep.items()}
            print('character presence per episode (mean of top 10 z):',
                  {e: round(float(np.mean(sorted(v)[-10:])), 2) for e, v in per_ep.items()},
                  '| share of shots that look like them:', {e: round(v, 2) for e, v in share.items()}, flush=True)
            weak = [e for e, v in share.items() if v < (0.15 if CHAR_LOCK else 0.04) and max(share.values()) >= 0.12]   # character barely in this episode: drop it
            if weak and len(weak) < len(share):
                print('dropping episodes without the character:', weak, flush=True)
                cands = [s for s in cands if s['ep'] not in weak]
            n_need = int(os.environ.get('CHAR_MIN_SHOTS', 45))
            REL_MIN = float(os.environ.get('CHAR_REL_MIN', 0.04))     # identity is never relaxed: the shot must look more like
            ACT_MIN = float(os.environ.get('CHAR_ACT_MIN', 0.0))           # after the narration: fight shots only, never relaxed
            if CHAR_LOCK:
                REL_MIN = max(REL_MIN, CHAR_REL_MIN_STRICT)
            ident = [s for s in cands if s.get('rel', 0) >= REL_MIN and s['act_z'] >= ACT_MIN
                     and (not CHAR_LOCK or s.get('_strict'))]     # the topic than like ANY other character (Nezuko vs Daki)
            print(f'identity check "{CHAR_NAME}": {len(ident)} of {len(cands)} shots clearly them in a fight (rel>={REL_MIN}, act_z>={ACT_MIN})', flush=True)
            if len(ident) < int(os.environ.get('CHAR_MIN_IDENT', 10)):
                raise SystemExit(f'character gate: only {len(ident)} shots clearly show {CHAR_NAME}; refusing to fill with look-alikes')
            if CHAR_LOCK and len(ident) < int(os.environ.get('CHAR_LOCK_MIN_SHOTS', 24)):
                raise SystemExit(f'CHAR_LOCK: only {len(ident)} strictly-verified {CHAR_NAME} fight shots; refusing a thin edit')
            for thr in (0.6, 0.35, 0.1, -0.15, -0.4):                   # strictest bar that still fills the edit (only the bar, never identity)
                keep = [s for s in ident if s['char_z'] >= thr and s['act_z'] >= -0.8]
                if len(keep) >= n_need:
                    break
            if DROP_STYLE:                                            # purity first: every clearly-them fight shot, nothing else
                keep, thr = list(ident), 'identity+action'
            for s in keep:                                            # action + character lift the drops and the fast cuts
                s['impact'] += 0.9 * s['char_z'] + 0.6 * s['act_z']
                s['calm'] += 0.8 * s['char_z']
            print(f'character filter "{CHAR_NAME}": kept {len(keep)} of {len(cands)} scored shots (bar z>={thr})', flush=True)
            pool = keep
    return pool


purity_pct = IMPACT_PCT if DROP_STYLE else None


def _curated_windows():
    """Hand-checked fight windows for this character (fight_windows.json), keyed by full episode code."""
    try:
        fw = json.load(open('fight_windows.json'))
    except Exception:
        return {}
    slug = os.environ.get('CHAR_SLUG', '').strip().lower()
    return {_k(e): [tuple(w) for w in v] for e, v in fw.get(slug, {}).items()} if slug else {}


def _auto_slug():                                                     # no character (topic guess): any-fight windows
    return os.environ.get('CHAR_SLUG', '').strip().lower() or ('' if CHAR_NAME else '_fight')


def _cached_auto_windows():
    """fight windows detected automatically by earlier runs (fight_windows.json -> _auto -> slug -> episode)"""
    slug = _auto_slug()
    try:
        fw = json.load(open('fight_windows.json')).get('_auto', {}).get(slug, {}) if slug else {}
        return {_k(e): [tuple(w) for w in d['windows']] for e, d in fw.items()
                if (d.get('source') == 'vision' or not VISION_ON) and (d.get('windows') or d.get('source') == 'vision')}
    except Exception:
        return {}


def _save_auto_windows(det, anchors, source='auto'):
    """remember detected windows so later runs reuse them; hand-checked entries are never touched"""
    slug = _auto_slug()
    if not slug or not det:
        return
    try:
        fw = json.load(open('fight_windows.json'))
        auto = fw.setdefault('_auto', {}).setdefault(slug, {})
        for e, w in det.items():
            auto[e] = dict(windows=[[round(a, 1), round(b, 1)] for a, b in w], source=source, character=CHAR_NAME,
                           anchors=sum(1 for s in anchors if s['ep'] == e), detected=time.strftime('%Y-%m-%d', time.gmtime()))
        fw['_doc_auto'] = ('_auto: fight windows found automatically (_auto_fight_windows) for characters without hand-checked '
                           'windows, cached so later runs reuse them. Hand-checked entries stay at the top level.')
        json.dump(fw, open('fight_windows.json', 'w'), indent=1)
        print('drop style: cached auto fight windows for', slug, sorted(det), flush=True)
    except Exception as ex:
        print('could not cache auto fight windows:', ex, flush=True)


def _auto_fight_windows(full_pool, anchors, rel_of, act_of=None):
    """Any anime, any character: a fight is a sustained stretch of hot shots (heat = impact + 0.6 * CLIP action z for
    the shots charvis scored; hot = top 65% of the episode; hot shots no more than 6 s apart, 10 s+ long, 4+ shots).
    It is this character's fight when clear-identity shots sit inside it and, on balance, the stretch does not read as
    someone else. Tuned offline against the hand-checked Gojo windows (S1E07, S2E04, S2E09): recall 75.5% of curated
    seconds at 41.3% precision (the old 60th-percentile / 4 s rule: recall 11.5%, precision 21.7%)."""
    HOT_PCT = float(os.environ.get('FIGHT_HOT_PCT', 35))
    GAP = float(os.environ.get('FIGHT_GAP', 6.0))
    ACT_W = float(os.environ.get('FIGHT_ACT_W', 0.6))
    act_of = act_of or {}
    heat = lambda s: s['impact'] + ACT_W * act_of.get((s['ep'], s['s']), 0.0)
    win = {}
    for ep in sorted({s['ep'] for s in full_pool}):
        sh_ = sorted((s for s in full_pool if s['ep'] == ep), key=lambda s: s['s'])
        if len(sh_) < 8:
            continue
        hot_gate = float(np.percentile([heat(s) for s in sh_], HOT_PCT))
        segs, cur = [], None
        for s in sh_:
            if heat(s) < hot_gate:
                continue
            if cur and s['s'] - cur[1] <= GAP:
                cur[1] = s['e']; cur[2] += 1
            else:
                cur = [s['s'], s['e'], 1]; segs.append(cur)
        for a, b, k in segs:
            if b - a < 10.0 or k < 4:
                continue
            inside = lambda s: s['ep'] == ep and a - 0.5 <= s['s'] and s['e'] <= b + 0.5
            n_anchor = sum(1 for s in anchors if inside(s))
            rels = [r for s, r in rel_of if inside(s)]
            if n_anchor >= 2 or (n_anchor >= 1 and rels and float(np.mean(rels)) >= 0.0):
                win.setdefault(ep, []).append((a - 2.0, b + 2.0))
    return win


RIVALS = {'Satoru Gojo': ['Toji Fushiguro', 'Yuji Itadori', 'Jogo', 'Suguru Geto', 'Mahito', 'Ryomen Sukuna']}
NONCOMBAT_MAX = -0.003                                                # charvis noncombat score above this: never a fight shot
                                                                      # (Gojo windows: title logo .13, Halloween crowd .05, mahjong .03,
                                                                      #  Joker cosplayer .007, opening shots .01; fight shots <= -0.02)


# ---------------------------------------------------------------- 4c. vision-checked fight windows (no hand-checking)
# A new anime / character gets the same kind of windows a person would pick from frame sheets: hot stretches of the
# episode are cut into <= 60 s chunks, 8 frames of each are tiled into one numbered sheet, and a Groq vision model says
# whether it is a fight and which tiles show the character. Confirmed chunks become the windows (source 'vision'),
# cached in fight_windows.json -> _auto so later runs reuse them. (Sukuna run 45118648741: CLIP-anchor windows were mostly
# other characters; hand-checked windows fixed it, this does the same check automatically.)
VISION_ON = os.environ.get('FIGHT_VISION', '1') == '1' and bool(os.environ.get('GROQ_API_KEY', '').strip())
_VISION_MODEL = []


def _vision_model():
    if _VISION_MODEL:
        return _VISION_MODEL[0]
    import urllib.request
    key = os.environ['GROQ_API_KEY'].strip(); mdl = os.environ.get('FIGHT_VISION_MODEL', '').strip()
    if not mdl:
        try:
            r = urllib.request.Request('https://api.groq.com/openai/v1/models',
                                       headers={'Authorization': f'Bearer {key}', 'User-Agent': 'anidoc/1.0'})
            ids = [m['id'] for m in json.load(urllib.request.urlopen(r, timeout=30))['data']]
            pref = ['llama-4-scout', 'llama-4-maverick', 'vision', '-vl', 'vl-']
            ok = sorted([m for m in ids if any(p_ in m for p_ in pref)], key=lambda m: next(i for i, p_ in enumerate(pref) if p_ in m))
            mdl = ok[0] if ok else ''
            print('vision models:', ok, flush=True)
        except Exception as ex:
            print('vision model list failed:', ex, flush=True)
            mdl = 'meta-llama/llama-4-scout-17b-16e-instruct'
    _VISION_MODEL.append(mdl)
    return mdl


def _sheet(code, times):
    import base64, cv2
    cap = cv2.VideoCapture(SRC(code)); tiles = []
    for i, t in enumerate(times):
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0); ok, fr = cap.read()
        fr = cv2.resize(fr, (320, 180)) if ok else np.zeros((180, 320, 3), np.uint8)
        cv2.rectangle(fr, (0, 0), (34, 30), (0, 0, 0), -1)
        cv2.putText(fr, str(i + 1), (4, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        tiles.append(fr)
    cap.release()
    while len(tiles) % 4:
        tiles.append(np.zeros((180, 320, 3), np.uint8))
    img = np.vstack([np.hstack(tiles[r:r + 4]) for r in range(0, len(tiles), 4)])
    return base64.b64encode(cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()).decode()


def _ask_vision(code, a, b, times):
    import urllib.request
    look = ''
    try:
        import charvis
        look = charvis.lore_series(os.environ.get('CHAR_SERIES', '')).get(CHAR_NAME, {}).get('look', '')
    except Exception:
        pass
    series = os.environ.get('CHAR_SERIES', '') or code.split(':')[0].replace('-', ' ')
    who = CHAR_NAME or 'the fighters'
    prompt = (f'Contact sheet of {len(times)} numbered frames (left to right, top to bottom) from the anime {series}, '
              f'{a:.0f}-{b:.0f} s of one episode. Character: {who}' + (f' ({look})' if look else '') + '.\n'
              'Answer with JSON only: {"fight": true or false, "tiles": [numbers of the frames where ' + who +
              ' is clearly visible]}. "fight" is true only when these frames are an action / combat scene (attacks, '
              'techniques, clashes, powering up), not talking, comedy, crowds, flashbacks of daily life or title cards. ' +
              ('Only list a tile when you are confident it is ' + CHAR_NAME + ', not another character.' if CHAR_NAME else
               'List the tiles that show fighting.'))
    body = dict(model=_vision_model(), temperature=0.0, max_tokens=200,
                messages=[dict(role='user', content=[dict(type='text', text=prompt),
                                                     dict(type='image_url', image_url=dict(url='data:image/jpeg;base64,' + _sheet(code, times)))])])
    for attempt in range(3):
        try:
            req = urllib.request.Request('https://api.groq.com/openai/v1/chat/completions', method='POST', data=json.dumps(body).encode(),
                                         headers={'Authorization': 'Bearer ' + os.environ['GROQ_API_KEY'].strip(),
                                                  'Content-Type': 'application/json', 'User-Agent': 'anidoc/1.0'})
            out = json.load(urllib.request.urlopen(req, timeout=60))['choices'][0]['message']['content']
            js = json.loads(re.search(r'\{.*\}', out, re.S).group(0))
            return bool(js.get('fight')), [int(t) for t in js.get('tiles') or [] if str(t).isdigit() and 1 <= int(t) <= len(times)]
        except Exception as ex:
            err = getattr(ex, 'code', None)
            print(f'vision check {code} {a:.0f}-{b:.0f} failed ({attempt + 1}):', ex, flush=True)
            time.sleep(8 if err == 429 else 2)
    return None


def _vision_windows(full_pool, eps):
    """vision-checked fight windows for the episodes in eps; {} when the vision model is unusable"""
    if not _vision_model():
        print('vision fight check skipped: no vision model on this Groq key', flush=True)
        return {}
    HOT_PCT = float(os.environ.get('FIGHT_HOT_PCT', 35)); GAP = float(os.environ.get('FIGHT_GAP', 6.0))
    CHUNK = float(os.environ.get('FIGHT_CHUNK', 60.0)); MAX_CALLS = int(os.environ.get('FIGHT_VISION_CALLS', 48))
    MIN_TILES = int(os.environ.get('FIGHT_VISION_TILES', 2))
    chunks = []
    for ep in eps:
        sh_ = sorted((s for s in full_pool if s['ep'] == ep), key=lambda s: s['s'])
        if len(sh_) < 8:
            continue
        gate = float(np.percentile([s['impact'] for s in sh_], HOT_PCT)); segs, cur = [], None
        for s in sh_:
            if s['impact'] < gate:
                continue
            if cur and s['s'] - cur[1] <= GAP:
                cur[1] = s['e']; cur[2] += 1
            else:
                cur = [s['s'], s['e'], 1]; segs.append(cur)
        for a, b, k in segs:
            if b - a < 10.0 or k < 4:
                continue
            n = max(1, int(np.ceil((b - a) / CHUNK)))
            for i in range(n):
                ca, cb = a + (b - a) * i / n, a + (b - a) * (i + 1) / n
                hot = float(np.mean([s['impact'] for s in sh_ if ca <= s['s'] < cb] or [0]))
                chunks.append((ep, ca, cb, hot))
    eps_order = {e: i for i, e in enumerate(eps)}
    chunks.sort(key=lambda c: (eps_order[c[0]], -c[3]))                 # earlier (stronger) episodes first, hottest chunks first
    win, calls, fails, checked = {}, 0, 0, set()
    for ep, a, b, _ in chunks:
        if calls >= MAX_CALLS:
            break
        times = [a + (b - a) * (i + 0.5) / 8 for i in range(8)]
        r = _ask_vision(ep, a, b, times); calls += 1
        if r is None:
            fails += 1
            if fails >= 3 and not win:
                print('vision check unusable: falling back to CLIP-anchor windows', flush=True)
                return {}
            continue
        checked.add(ep)
        fight, tiles = r
        print(f'vision {ep} {a:.0f}-{b:.0f}s: fight={fight} {CHAR_NAME} tiles={tiles}', flush=True)
        if fight and (len(tiles) >= MIN_TILES or not CHAR_NAME):
            ts = [times[t - 1] for t in tiles] if CHAR_NAME and tiles else [a, b]
            lo, hi = max(a, min(ts) - (b - a) / 8), min(b, max(ts) + (b - a) / 8)   # trim to where the character is
            win.setdefault(ep, []).append((lo - 1.0, hi + 1.0))
        time.sleep(float(os.environ.get('FIGHT_VISION_SLEEP', 2.5)))
    for ep in win:
        m = []
        for a, b in sorted(win[ep]):
            if m and a <= m[-1][1] + 3:
                m[-1] = (m[-1][0], max(m[-1][1], b))
            else:
                m.append((a, b))
        win[ep] = m
    for ep in checked:
        win.setdefault(ep, [])                                         # checked, no fight of theirs: remember that too
    print(f'vision fight windows ({calls} checks):', {e: [(round(a), round(b)) for a, b in v] for e, v in win.items()}, flush=True)
    return win


def _drop_char_pool(full_pool):
    """Character purity for the drop edit, for any anime and any character. Shots come ONLY from the character's
    fights: hand-checked windows (fight_windows.json) when the character has them, else fight stretches detected
    automatically. Inside a fight a shot still goes if it clearly shows someone else (opponent solo, other characters),
    reads as calm (talking, idle, crowd) or is too dark to read. Impact >= p85 first."""
    global purity_pct
    import charvis
    if not _PROMPTS_ADDED:
        _PROMPTS_ADDED.append(1)
        charvis.ACTION += ['an anime character powering up with a glowing aura and crackling energy',
                           'an anime character awakening with glowing eyes and a burst of cursed energy',
                           'an anime character dashing through the air mid-attack with speed lines']
        charvis.CALM += ['a crowd of anime characters watching and reacting in shock',
                         'an anime close-up of a character talking with a still face',
                         'anime characters standing around in conversation',
                         'anime students playing baseball on a sports field',
                         'a comedic chibi anime reaction with blushing cheeks']
    cv_ = charvis.get(CHAR_NAME, os.environ.get('CHAR_SERIES', ''))
    if cv_ is None:
        raise RuntimeError('charvis unavailable')
    if CHAR_LOCK and not cv_.image_mode:
        raise RuntimeError(f'CHAR_LOCK: no picture refs for {CHAR_NAME}; refusing text-only identity')
    imp = [s['impact'] for s in full_pool]
    curated = {e: w for e, w in _curated_windows().items() if any(s['ep'] == e for s in full_pool)}
    if not curated and VISION_ON and CHAR_NAME:                       # no hand-checked windows: the vision check picks them
        pool_eps = list(dict.fromkeys(s['ep'] for s in full_pool))
        cached = _cached_auto_windows()
        todo = [e for e in pool_eps if e not in cached]
        vw = _vision_windows(full_pool, todo) if todo else {}
        if vw:
            _save_auto_windows(vw, [], source='vision')
        vw.update({e: cached[e] for e in pool_eps if e in cached})
        curated = {e: w for e, w in vw.items() if w}
        if curated:
            print('drop style: vision-checked fight windows used like hand-checked ones', flush=True)
    in_win = lambda s, win: any(a <= s['s'] and s['e'] <= b for a, b in win.get(s['ep'], []))
    lo_imp = float(np.percentile(imp, float(os.environ.get('CHAR_LOCK_LO_PCT', 35)) if CHAR_LOCK else 55))
    cands = [s for s in full_pool if (in_win(s, curated) if curated else s['impact'] >= lo_imp)]
    if action_check.is_enabled():
        _nb = [s for s in cands if not s.get('ban_drop')]
        if len(_nb) >= 12:
            cands = _nb
    if CHAR_LOCK:                                       # 5 frames per shot, 4+ must pass; medians for scores, median-rel frame for mine/vs/look
        _sc3 = cv_.score([(SRC(s['ep']), s['s'] + f_ * (s['e'] - s['s'])) for s in cands for f_ in (0.1, 0.3, 0.5, 0.7, 0.9)])
        _grouped = []
        for _i, s in enumerate(cands):
            _raw = _sc3[5 * _i:5 * _i + 5]
            _g = [r for r in _raw if r]
            if len(_g) < 4:
                continue
            _med = sorted(_g, key=lambda r: r.get('rel', 0.0))[len(_g) // 2]
            _grouped.append(dict(s, rel=float(np.median([r['rel'] for r in _g])), char=float(np.median([r['char'] for r in _g])),
                                 action=float(np.median([r['action'] for r in _g])), noncombat=_med.get('noncombat', -1.0),
                                 mine=_med.get('mine'), vs={k: v for k, v in (_med.get('vs') or {}).items() if v is not None},
                                 look_me=_med.get('look_me'), look_vs=_med.get('look_vs') or {},
                                 _strict=charvis.strict_pass_n([None if r is None else r.get('rel', 0.0) for r in _raw], CHAR_REL_MIN_STRICT, 4, 4)))
        cands = _grouped
    else:
        res = cv_.score([(SRC(s['ep']), (s['s'] + s['e']) / 2) for s in cands])
        cands = [dict(s, rel=r['rel'], char=r['char'], action=r['action'], noncombat=r.get('noncombat', -1.0),
                      mine=r.get('mine'), vs={k: v for k, v in (r.get('vs') or {}).items() if v is not None},
                      look_me=r.get('look_me'), look_vs=r.get('look_vs') or {})
                 for s, r in zip(cands, res) if r]
    Az = z([s.get('act', s['action']) if action_check.is_enabled() else s['action'] for s in cands]); Cz = z([s['char'] for s in cands])
    for i, s in enumerate(cands):
        s['act_z'], s['char_z'] = float(Az[i]), float(Cz[i])
    REL_MIN = float(os.environ.get('CHAR_REL_MIN', 0.04))
    anchors = [s for s in cands if s['rel'] >= REL_MIN and (not CHAR_LOCK or s.get('_strict'))]
    if curated:
        win, how = curated, 'hand-checked'
    else:                                                             # auto windows found by an earlier run are reused
        cached = _cached_auto_windows()
        pool_eps = sorted({s['ep'] for s in full_pool})
        win = {e: cached[e] for e in pool_eps if cached.get(e)}
        todo = [e for e in pool_eps if e not in win]
        det = _auto_fight_windows([s for s in full_pool if s['ep'] in todo], anchors, [(s, s['rel']) for s in cands],
                                  {(s['ep'], s['s']): s['act_z'] for s in cands}) if todo else {}
        win.update(det)
        how = f"detected {sorted(det)}" + (f" + cached {sorted(e for e in win if e not in det)}" if len(win) > len(det) else '')
        _save_auto_windows(det, anchors)
        if not win:                                                   # nothing reads as a fight: stay close to the anchors
            for s in anchors:
                win.setdefault(s['ep'], []).append((s['s'] - 12, s['e'] + 12))
            how = 'anchor +-12 s (no fight stretch detected)'
    print(f'drop style: {len(anchors)} anchor shots clearly {CHAR_NAME}; {how} fight windows:',
          {e: [(round(a), round(b)) for a, b in v] for e, v in win.items()}, flush=True)
    BRIGHT_MIN = float(os.environ.get('DROP_BRIGHT_MIN', 32))
    NC_MAX = float(os.environ.get('DROP_NONCOMBAT_MAX', NONCOMBAT_MAX))
    AUTO_REL = float(os.environ.get('DROP_AUTO_REL_MIN', 0.02))
    CUR_REL = float(os.environ.get('DROP_CURATED_REL_MIN', -0.035))   # -0.05 let Toji / Jogo close-ups in (rel -0.04..-0.05)
    noncombat = [s for s in cands if in_win(s, win) and s['noncombat'] > NC_MAX]   # crowd / costume / title card / empty sky,
    if noncombat:                                                     # even inside a hand-checked window
        print(f'drop style: {len(noncombat)} non-combat shots out of the fight windows (crowd, title card, scenery):',
              [(s_['ep'].split(':')[-1], round(s_['s'])) for s_ in noncombat[:12]], flush=True)
    # rivals: the characters this one fights / stands next to. The shot must look more like the target than like each
    # of them by a margin (Gojo run 44315756019: Toji close-ups at rel -0.03, Yuji and Jogo shots got in)
    rivals = [r for r in RIVALS.get(CHAR_NAME, []) + [r for r in os.environ.get('CHAR_RIVALS', '').split(',') if r.strip()]]
    tally = {}
    for s in cands:
        if s['vs']:
            b = max(s['vs'], key=s['vs'].get); tally[b] = tally.get(b, 0) + 1
    rivals = list(dict.fromkeys([r.strip() for r in rivals] + sorted(tally, key=lambda k: -tally[k])[:6]))
    rivals = [r for r in rivals if r != CHAR_NAME]

    def riv_margin(s):
        if s.get('mine') is None or not s['vs']:
            return s['rel']
        their = [s['vs'][r] for r in rivals if r in s['vs']]
        return s['mine'] - max(their) if their else s['rel']
    for s in cands:
        s['riv'] = riv_margin(s)
    # look veto: CLIP's reading of the look descriptions ("spiky pink hair ...", "volcano-shaped head ..."), each centred on
    # the pool's mean; a shot that reads as a rival's look clearly more than the target's goes (Yuji close-ups at S1E07
    # 941/1079 passed every reference check). Offline on 209 Gojo-window shots: wrong picks 3 -> 1, Gojo shots 51 -> 46.
    LOOK_MIN = float(os.environ.get('DROP_LOOK_MIN', -0.04))
    lk = [s for s in cands if s.get('look_me') is not None and s['look_vs']]
    lk_ids = {id(s) for s in lk}
    if len(lk) >= 20:
        mu_me = float(np.mean([s['look_me'] for s in lk]))
        mu = {r: float(np.mean([s['look_vs'][r] for s in lk if r in s['look_vs']])) for r in rivals if any(r in s['look_vs'] for s in lk)}
        for s in cands:
            if id(s) in lk_ids and mu:
                s['look'] = (s['look_me'] - mu_me) - max(s['look_vs'][r] - mu[r] for r in mu if r in s['look_vs'])
            else:
                s['look'] = 0.0
    else:
        for s in cands:
            s['look'] = 0.0
    base = lambda s: in_win(s, win) and s['bright'] >= BRIGHT_MIN and s['noncombat'] <= NC_MAX
    gate_of = lambda pct: float(np.percentile([s['impact'] for s in cands] if curated else imp, pct))
    target = int(os.environ.get('DROP_PURE_TARGET', 40))
    # identity ladder, strictest first: (rel vs everyone, margin vs the rivals). Relaxed one step at a time only while
    # fewer than `target` shots pass at the p50 impact gate; the last step is the old rule.
    if curated:
        ladder = [(0.01, 0.03), (0.0, 0.02), (0.0, 0.0), (-0.01, 0.01), (-0.01, 0.0), (-0.02, 0.0), (CUR_REL, -9.0)]
    else:
        ladder = [(max(AUTO_REL, 0.04), 0.02), (max(AUTO_REL, 0.02), 0.03), (AUTO_REL, 0.02), (AUTO_REL, 0.0), (AUTO_REL, -9.0)]
    floor = int(os.environ.get('DROP_PURE_FLOOR', 24))               # below this even the loosest checked step is too thin
    g50, g75 = gate_of(50.0), gate_of(75.0)
    need_ = DROP_NEED
    levels = []
    for rmin, mmin in ladder:
        pure = [s for s in cands if base(s) and s['rel'] >= rmin and s['riv'] >= mmin and s['look'] >= LOOK_MIN
                and (not CHAR_LOCK or s.get('_strict'))
                and (curated or s['act_z'] >= -0.25)]
        at50, at75 = sum(s['impact'] >= g50 for s in pure), sum(s['impact'] >= g75 for s in pure)
        levels.append((rmin, mmin, pure, at50, at75))
        print(f'drop style: identity rel>={rmin} & {mmin:+.2f} over rivals: {len(pure)} shots in the windows, {at50} at p50, {at75} at p75', flush=True)
        if at75 >= need_ and mmin >= 0.0:
            break
    # a looser identity step (still ahead of every rival) beats an impact gate below p75: the first step with enough
    # shots at p75 wins; none -> the old rule (first step with `target` shots at p50)
    pick_ = next((L_ for L_ in levels if L_[4] >= need_ and L_[1] >= 0.0), None)
    if pick_ is None:
        pick_ = next((L_ for L_ in levels if L_[3] >= target), None)
    if pick_ is None:                                                 # nobody reached the target: the loosest checked step if it
        pick_ = levels[-2] if len(levels) >= 2 and levels[-2][3] >= floor else levels[-1]   # is not starved, else the old rule
    rmin, mmin, pure, at50, _ = pick_
    print(f'drop style: identity step rel>={rmin} & {mmin:+.2f} over rivals chosen ({at50} shots at p50)', flush=True)
    print(f'drop style: rivals {rivals}; {len(pure)} {CHAR_NAME} shots inside the fight windows', flush=True)
    need = DROP_NEED
    last = None
    for pct in (IMPACT_PCT, 75.0, 65.0, 50.0, 40.0, 30.0):
        if pct < 50.0 and (len(keep) >= target or not curated):                        # below p50 only while the stricter identity leaves it thin
            pct = last                                                # (hand-checked windows are all fight: lower impact is still them fighting)
            break
        gate = gate_of(pct)
        keep = [s for s in pure if s['impact'] >= gate]
        print(f'drop style: p{pct:.0f} gate {gate:.3f}: {len(keep)} pure {CHAR_NAME} combat shots', flush=True)
        last = pct
        if len(keep) >= need:
            break
    purity_pct = pct
    if len(keep) < 6:
        raise SystemExit(f'drop style: only {len(keep)} clean {CHAR_NAME} combat shots; refusing to fill with other characters')
    if CHAR_LOCK and len(keep) < int(os.environ.get('CHAR_LOCK_MIN_SHOTS', 24)):
        raise SystemExit(f'CHAR_LOCK: only {len(keep)} strictly-verified {CHAR_NAME} combat shots; refusing a thin edit')
    if action_check.is_enabled():
        _min_act = float(os.environ.get('GATE_ACT_MIN', 0.025))
        _act_keep = [s for s in keep if not s.get('ban_drop') and (s.get('act', 0.0) >= _min_act or s.get('act', 0.0) > s.get('ep_act_p70', -9.0))]
        if len(_act_keep) >= min(12, need):
            keep = _act_keep
    for s in keep:
        s['impact'] += 0.6 * max(0.0, s['char_z']) + 0.6 * s['act_z']
    return keep


if CHAR_NAME and DROP_STYLE:
    try:
        pool = _drop_char_pool(full_pool)
    except SystemExit:
        raise
    except Exception as ex:
        if CHAR_LOCK:
            raise SystemExit(f'CHAR_LOCK: character filter failed ({ex}); refusing motion-only picks')
        print('character filter failed, impact-gated motion picks only:', ex, flush=True)
    if purity_pct != IMPACT_PCT:
        print(f'WARNING drop style: impact gate relaxed to p{purity_pct:.0f} to find enough {CHAR_NAME} shots', flush=True)
elif DROP_STYLE and FALLBACK_AUTO_WINS:
    _in_fb = lambda s_: any(a_ <= s_['s'] and s_['e'] <= b_ for a_, b_ in FALLBACK_AUTO_WINS.get(s_['ep'], []))
    _fp = [s_ for s_ in pool if _in_fb(s_)]
    if len(_fp) < 12:
        _fp = [s_ for s_ in full_pool if _in_fb(s_) and not s_.get('ban_drop')]
    if len(_fp) >= 8:
        print(f'drop style: series auto fight windows keep {len(_fp)} shots', flush=True)
        pool = _fp
elif DROP_STYLE and VISION_ON:                                        # no character (topic guess): fights only, still
    try:                                                              # (run 45147032793: noodle-eating / screaming gags got in)
        _eps = list(dict.fromkeys(s_['ep'] for s_ in full_pool))
        _cw = _cached_auto_windows()
        _todo = [e for e in _eps if e not in _cw]
        _vw = _vision_windows(full_pool, _todo) if _todo else {}
        if _vw:
            _save_auto_windows(_vw, [], source='vision')
        _vw.update({e: _cw[e] for e in _eps if e in _cw})
        _in = lambda s_: any(a_ <= s_['s'] and s_['e'] <= b_ for a_, b_ in _vw.get(s_['ep'], []))
        _fp = [s_ for s_ in pool if _in(s_)]
        if len(_fp) < DROP_NEED:                                      # thin: every shot inside the fights above the median
            _inw = [s_ for s_ in full_pool if _in(s_)]
            if _inw:
                _g = float(np.percentile([s_['impact'] for s_ in _inw], 50))
                _fp = [s_ for s_ in _inw if s_['impact'] >= _g]
        if len(_fp) >= 12:
            print(f'drop style: vision fight windows keep {len(_fp)} shots (no character filter)', flush=True)
            pool = _fp
        else:
            print(f'drop style: vision fight windows too thin ({len(_fp)}); impact-gated picks', flush=True)
    except Exception as ex:
        print('vision fight filter failed:', ex, flush=True)
elif CHAR_NAME:
    try:
        pool = _char_filter(pool)
    except Exception as ex:                                           # fail-safe: motion-only picks
        if CHAR_LOCK:
            raise SystemExit(f'CHAR_LOCK: character filter failed ({ex}); refusing motion-only picks')
        print('character filter failed, motion-only picks:', ex, flush=True)

if DROP_STYLE and any('_read_metrics' not in s for s in pool):
    pool = _filter_readable_shots(pool)

# ---------------------------------------------------------------- 5. music
song_path = f'music/{song}.mp3'
import librosa
y, sr = librosa.load(song_path, sr=22050, mono=True)
tempo, beats = librosa.beat.beat_track(y=y, sr=sr, units='time')
tempo = float(np.atleast_1d(tempo)[0])
while tempo < 100: tempo *= 2
while tempo > 180: tempo /= 2
P = 60.0 / tempo
rms = librosa.feature.rms(y=y, hop_length=512)[0]
rt = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=512)
song_len = len(y) / sr
need = TEMPLATE_BEATS * P
if DROP_STYLE:                                                        # only the part after the drop has to fit in the song
    need = DROP_BEAT * P + MAX_SECONDS


def level(t0, t1):
    m = (rt >= t0) & (rt < t1)
    return float(rms[m].mean()) if m.any() else 0.0


best, drop_t = -1e9, None
MIN_START = float(os.environ.get('MIN_SONG_START', 0))               # narration bed plays the song right before the edit
for b in beats:
    if b - (DROP_BEAT - START_BEAT) * P < MIN_START:
        continue
    if b - DROP_BEAT * P < 0 or b - DROP_BEAT * P + need > song_len:
        continue
    jump = level(b, b + 8 * P) - level(b - 8 * P, b)
    if jump > best:
        best, drop_t = jump, float(b)
if drop_t is None:
    drop_t = max(DROP_BEAT * P, MIN_START + (DROP_BEAT - START_BEAT) * P)
    if DROP_STYLE:                                                    # still land it on a real beat
        later = [float(b) for b in beats if b >= drop_t]
        drop_t = later[0] if later else drop_t
song_start = max(0.0, drop_t - (DROP_BEAT - START_BEAT) * P)
print(f'tempo {tempo:.1f} beat {P:.4f}s drop {drop_t:.2f}s start {song_start:.2f}s', flush=True)
_onv = librosa.onset.onset_strength(y=y, sr=sr)                       # how hard the music hits on each beat (pro cut accents)
_ont = librosa.times_like(_onv, sr=sr)


def beat_hit(j):
    t_ = song_start + (j - START_BEAT) * P
    i_ = int(np.searchsorted(_ont, t_))
    return float(_onv[max(0, i_ - 2):i_ + 3].max(initial=0))

# ---------------------------------------------------------------- 6. fill the template
tmpl = [tuple(map(int, l.split()[:2])) for l in open('template.txt')]
max_beats = START_BEAT + int(MAX_SECONDS / P)                         # keep every edit to its length, whatever the tempo
tmpl = [(a, min(b, max_beats)) for a, b in tmpl if START_BEAT <= a < max_beats]
if DROP_STYLE:                                                        # fast section: one cut on every beat from the drop
    tmpl = [(j, j + 1) for j in range(max(START_BEAT, DROP_BEAT), max_beats)]
    _max_hold_s = float(os.environ.get('DROP_HOLD_MAX', 2.0))
    _max_hb = max(1, min(4, int(np.floor((_max_hold_s - 0.02) / P))))
    if os.environ.get('DROP_GROUP', '1' if PRO_CUT else '0') == '1' and len(tmpl) > 8:   # one cut per beat felt flat: cut on every bar start and on
        _env = librosa.onset.onset_strength(y=y, sr=sr)               # the strong hits, hold the weak beats (never > 2.0 s)
        _ts = librosa.times_like(_env, sr=sr)
        _bt = lambda j: song_start + (j - START_BEAT) * P
        _st = {j: float(_env[max(0, np.searchsorted(_ts, _bt(j)) - 2):np.searchsorted(_ts, _bt(j)) + 3].max(initial=0))
               for j, _ in tmpl}
        _med = float(np.median(list(_st.values())))
        cuts_, last_ = [], None
        _j0, _jn = max(START_BEAT, DROP_BEAT), max_beats
        _tail = max(1, int(np.round(float(os.environ.get('REF_END_HOLD', 2.0)) / P))) if REF else 0
        _fin_beat = max(_j0 + 1, _jn - _tail) if REF else _jn
        _beat_cap = 1 if P >= 0.40 else (2 if len(pool) < max(26, int(0.75 * max(1, _fin_beat - _j0))) else min(2, _max_hb))
        for j, _ in tmpl:
            if REF and j >= _fin_beat:
                break
            if REF:                                                   # 4PZ0L5f8vmE energy + ANIMEX arc: punchy fast cuts up front, selective hero holds later, 2s white-out finish
                fr_ = (j - _j0) / max(1, _fin_beat - _j0)
                if fr_ < 0.25 or (_beat_cap == 1 and fr_ < 0.55):
                    ok_ = _st[j] >= _med * 0.90 or (last_ is not None and j - last_ >= 1)
                elif fr_ < 0.60:
                    ok_ = _st[j] >= _med * 1.15 or (last_ is not None and j - last_ >= _beat_cap)
                elif fr_ < 0.85:
                    ok_ = (j - DROP_BEAT) % 4 == 0 or ((j - DROP_BEAT) % 2 == 0 and _st[j] >= _med * 1.15) or (last_ is not None and j - last_ >= min(2, _max_hb))
                else:
                    ok_ = (j - DROP_BEAT) % 4 == 0 or (last_ is not None and j - last_ >= _max_hb)
                if last_ is None or ok_:
                    cuts_.append(j); last_ = j
                continue
            if last_ is None or (j - DROP_BEAT) % 4 == 0 or _st[j] >= _med * 1.1 or (last_ is not None and j - last_ >= min(2, _max_hb)):
                cuts_.append(j); last_ = j
        if REF and _fin_beat < _jn:
            if last_ is None:
                cuts_.append(_j0); last_ = _j0
            while _fin_beat - last_ > _max_hb:
                last_ += _max_hb
                cuts_.append(last_)
            if last_ < _fin_beat:
                cuts_.append(_fin_beat)
        tmpl = [(a_, b_) for a_, b_ in zip(cuts_, cuts_[1:] + [_jn])]
        print(f'drop style: {len(tmpl)} cuts (max_hold_beats={_max_hb}, {_max_hb * P:.2f}s) over {_jn - _j0} beats '
              f'({sum(b_ - a_ >= 2 for a_, b_ in tmpl[:-1])} pre-final holds, final {(tmpl[-1][1] - tmpl[-1][0]) * P:.2f}s)', flush=True)
n = len(tmpl)
second_drop = next((i for i, (a, b) in enumerate(tmpl) if a == 113), None)
pre = [i for i, (a, b) in enumerate(tmpl) if a < DROP_BEAT]
build2 = [i for i, (a, b) in enumerate(tmpl) if 109 <= a < 113]
taken, assign = set(), {}


def take(idx_list, key, min_len):
    cands = sorted((s for s in pool if id(s) not in taken), key=lambda s: -s[key])
    for i in idx_list:
        dur = (tmpl[i][1] - tmpl[i][0]) * P
        for s in cands:
            if id(s) in taken:
                continue
            if s['e'] - s['s'] >= min(dur * min_len, 3.0):
                assign[i] = s; taken.add(id(s)); break


# build-ups want faces: grab a frame from the best calm candidates and look for an anime face
try:
    import cv2
    casc = cv2.CascadeClassifier('lbpcascade_animeface.xml')
    for s in ([] if DROP_STYLE else sorted(pool, key=lambda s: -s['calm'])[:90]):
        t = (s['s'] + s['e']) / 2
        raw = sh_bytes(['ffmpeg', '-nostdin', '-v', 'error', '-ss', f'{t:.2f}', '-i', SRC(s['ep']), '-frames:v', '1',
                        '-vf', 'scale=480:270,format=gray', '-f', 'rawvideo', '-'])
        img = np.frombuffer(raw, np.uint8).reshape(270, 480)
        faces = casc.detectMultiScale(img, 1.1, 4, minSize=(40, 40))
        big = max((w * h for x, y, w, h in faces), default=0) / (480 * 270)
        s['calm'] += 2.5 if big > 0.04 else (1.2 if big > 0 else -0.5)
except Exception as ex:
    print('face check skipped', ex, flush=True)
take(pre + build2, 'calm', 0.8)                                      # build-ups: steady, readable shots
_pool_imp_p80 = float(np.percentile([x['impact'] for x in pool], 80)) if pool else 0.0
_act_min_g = float(os.environ.get('GATE_ACT_MIN', 0.025))
_use_gate_floor = action_check.is_enabled() and sum(not x.get('ban_drop') and x.get('act', 0.0) >= _act_min_g for x in pool) >= 10
_hero_hold_floor = min(0.0, float(np.percentile([x.get('hero', 0.0) for x in pool], 35))) if pool else -0.02
_use_hero_holds = action_check.is_enabled() and sum(
    not x.get('ban_drop') and x.get('act', 0.0) >= x.get('ep_act_p80', -9.0)
    and x.get('act_min', x.get('act', 0.0)) >= action_check.card_max()
    and x.get('hero', 0.0) >= _hero_hold_floor
    for x in pool
) >= 4


def _hold_eligible(s):
    if not action_check.is_enabled():
        return s['impact'] >= _pool_imp_p80
    base = (not s.get('ban_drop')) and s.get('act', 0.0) >= s.get('ep_act_p80', -9.0)
    if _use_hero_holds:
        return base and s.get('act_min', s.get('act', 0.0)) >= action_check.card_max() and s.get('hero', 0.0) >= _hero_hold_floor
    return base


def _fight_eligible(s):
    if not action_check.is_enabled():
        return True
    if _use_gate_floor:
        return (not s.get('ban_drop')) and s.get('act', 0.0) >= max(s.get('ep_act_p70', -9.0), _act_min_g)
    return (not s.get('ban_drop')) and s.get('act', 0.0) > s.get('ep_act_p70', -9.0)


def _shown_span(s, d, is_hold=False):
    L = s['e'] - s['s']
    if s.get('_sliced'):
        return (s['s'], min(s['e'], s['s'] + d))
    if '_fin_st' in s and L >= d:
        st = min(max(s['_fin_st'], s['s']), s['e'] - d)
        return (st, st + d)
    if DROP_STYLE and PRO_CUT and L >= d:
        pk_ = min(max(s.get('pk_t', (s['s'] + s['e']) / 2), s['s']), s['e'])
        lead = min(0.08, d * 0.3)
        st = min(max(pk_ - lead, s['s']), s['e'] - d)
        en = st + d
        if is_hold and d > P * 1.5:
            u1 = min(pk_ - s['s'], 3.0 * P)
            if u1 / P >= 1.3 and s['e'] - (pk_ - u1) >= u1 + (d - P) * 0.3:
                st = min(st, pk_ - u1)
                en = max(en, pk_ + (d - P) * 0.3)
        return (st, min(s['e'], en))
    return (s['s'] + (L - d) / 2, s['s'] + (L + d) / 2) if L >= d else (s['s'], s['e'])


_FIN_BAD_BANS = ('scenery', 'room', 'distant', 'clutter', 'comedy', 'limb', 'aftermath')


def _shot_slice_clean(s: dict, st0: float, dur: float, scores_map: dict | None = None) -> bool:
    """Check whether opening (+0.12s) and mid (+0.55*play) frames of a shot slice read cleanly."""
    play_d = min(max(0.0, s['e'] - s['s']), dur)
    lt = round(min(s['e'] - 0.05, st0 + 0.12), 3)
    mt = round(min(s['e'] - 0.05, st0 + 0.55 * play_d), 3)
    if scores_map is None:
        try:
            rl, rm = action_check.score_frames(SRC(s['ep']), [lt, mt])
        except Exception:
            return True
    else:
        rl = scores_map.get((s['ep'], lt))
        rm = scores_map.get((s['ep'], mt))
    cmax_val = action_check.card_max()
    bad_l = rl is None or rl.get('card') or rl.get('ban_kind') in _FIN_BAD_BANS or float(rl.get('hero', 0.0)) < -0.025 or float(rl.get('act', 0.0)) < cmax_val
    bad_m = rm is None or rm.get('card') or rm.get('ban_kind') in _FIN_BAD_BANS or float(rm.get('hero', 0.0)) < -0.025
    return not bad_l and not bad_m


def _pick_verified_finisher(cands: list[dict], fin_dur: float) -> dict | None:
    """Select the highest-ranked finisher whose actual leading and mid frames are clean combat sakuga."""
    ranked = action_check.rank_finisher_candidates(
        cands, card_max_val=action_check.card_max(), min_len=max(0.9, fin_dur * 0.65),
    )
    if not ranked:
        return None
    if not action_check.is_enabled():
        return ranked[0]
    probe = ranked[:8]
    specs = []
    by_ep_times = {}
    for s in probe:
        L = max(0.0, s['e'] - s['s'])
        pk = min(max(s.get('pk_t', (s['s'] + s['e']) / 2), s['s']), s['e'])
        lead = min(0.08, fin_dur * 0.3)
        if L >= fin_dur + 0.08:
            st0 = min(max(pk - lead, s['s']), s['e'] - fin_dur)
            cand_sts = [round(st0, 3), round(s['s'] + 0.45 * (L - fin_dur), 3), round(s['e'] - fin_dur, 3)]
            cand_sts = [c_ for c_ in dict.fromkeys(cand_sts) if s['s'] <= c_ and c_ + fin_dur <= s['e'] + 1e-4]
        else:
            cand_sts = [round(s['s'], 3)]
        play_d = min(L, fin_dur)
        for c_ in cand_sts:
            lt = round(min(s['e'] - 0.05, c_ + 0.12), 3)
            mt = round(min(s['e'] - 0.05, c_ + 0.55 * play_d), 3)
            by_ep_times.setdefault(s['ep'], []).extend([lt, mt])
            specs.append((s, c_))
    scores_map = {}
    try:
        for ep_k, ts_list in by_ep_times.items():
            uniq_ts = list(dict.fromkeys(ts_list))
            scored = action_check.score_frames(SRC(ep_k), uniq_ts)
            for t_k, res_k in zip(uniq_ts, scored):
                if res_k is not None:
                    scores_map[(ep_k, t_k)] = res_k
    except Exception:
        return ranked[0]
    for s, c_ in specs:
        if _shot_slice_clean(s, c_, fin_dur, scores_map=scores_map):
            if (s['e'] - s['s']) >= fin_dur:
                s['_fin_st'] = c_
            return s
    return ranked[0]


FIN = None
if DROP_STYLE and n > 2 and pool:                                     # the finisher: the strongest hero combat/aura shot,
    _fin_dur = (tmpl[n - 1][1] - tmpl[n - 1][0]) * P
    _fin_cands = ([s for s in pool if id(s) not in taken and _hold_eligible(s)]
                  or [s for s in pool if id(s) not in taken and _fight_eligible(s)]
                  or [s for s in pool if id(s) not in taken])
    FIN = _pick_verified_finisher(_fin_cands, _fin_dur)
    if FIN is not None:
        assign[n - 1] = FIN; taken.add(id(FIN))
heroes = [next(i for i, (a, b) in enumerate(tmpl) if a == DROP_BEAT)]
if second_drop is not None:
    heroes.append(second_drop)
take(heroes, 'impact', 0.5)                                          # the two drops: hardest hits
rest = [i for i in range(n) if i not in assign]
k = len(rest)
_avail = [s for s in pool if id(s) not in taken]
if os.environ.get('BALANCE_EPS') == '1' and len({s['ep'] for s in pool}) > 1:   # multi-fight edit: spread the cuts over every episode
    by_ep = {}
    for s in sorted(_avail, key=lambda s: -s['impact']):
        by_ep.setdefault(s['ep'], []).append(s)
    top, qs = [], list(by_ep.values())
    while len(top) < k and any(qs):
        for q in qs:
            if q and len(top) < k:
                top.append(q.pop(0))
    print('balanced cuts per episode:', {e: sum(t['ep'] == e for t in top) for e in by_ep}, flush=True)
elif DROP_STYLE:
    _ranked = sorted(_avail, key=lambda s: (1 if _hold_eligible(s) else 0, 1 if _fight_eligible(s) else 0, s['impact']), reverse=True)
    top = _ranked[:k]
else:
    top = sorted(_avail, key=lambda s: -s['impact'])[:k]
if DROP_STYLE:
    _hold_slots = [i for i in rest if tmpl[i][1] - tmpl[i][0] >= 2]
    _fast_slots = [i for i in rest if tmpl[i][1] - tmpl[i][0] < 2]
    _top_holds = sorted([s for s in top if _hold_eligible(s)], key=lambda s: -s['impact'])
    if action_check.is_enabled() and _hold_slots and _top_holds:
        _avg_hd = float(np.mean([(tmpl[i][1] - tmpl[i][0]) * P for i in _hold_slots]))
        _clean_holds = []
        for s in _top_holds:
            _ok_h = _shot_slice_clean(s, _shown_span(s, _avg_hd, is_hold=True)[0], _avg_hd)
            s['_clean_hold'] = _ok_h
            if _ok_h:
                _clean_holds.append(s)
        if len(_clean_holds) >= len(_hold_slots):
            _top_holds = _clean_holds
        else:
            _top_hold_ids = {id(x) for x in _top_holds}
            _extra_h = []
            for s in sorted(_avail, key=lambda s: -s['impact']):
                if id(s) not in _top_hold_ids and _hold_eligible(s):
                    _ok_h = _shot_slice_clean(s, _shown_span(s, _avg_hd, is_hold=True)[0], _avg_hd)
                    s['_clean_hold'] = _ok_h
                    if _ok_h:
                        _extra_h.append(s)
            _top_holds = _clean_holds + _extra_h
    for i, s in zip(_hold_slots, _top_holds):
        assign[i] = s; taken.add(id(s))
    _rem_top = sorted([s for s in _avail if id(s) not in taken], key=lambda s: -s['impact'])[:len([i for i in rest if i not in assign])]
    _rem_top.sort(key=lambda s: (s['ep'], s['s']))
    _rem_slots = [i for i in rest if i not in assign]
    for i, s in zip(_rem_slots, _rem_top):
        if tmpl[i][1] - tmpl[i][0] >= 2 and s.get('_clean_hold') is None and action_check.is_enabled():
            _avg_d = (tmpl[i][1] - tmpl[i][0]) * P
            s['_clean_hold'] = _shot_slice_clean(s, _shown_span(s, _avg_d, is_hold=True)[0], _avg_d)
        assign[i] = s; taken.add(id(s))
else:
    top.sort(key=lambda s: (s['ep'], s['s']))                            # story order through the fights
    for i, s in zip(rest, top):
        assign[i] = s; taken.add(id(s))


def _track_on():
    on = {}
    for i, s in assign.items():
        beats_i = tmpl[i][1] - tmpl[i][0]
        d_ = beats_i * P
        on.setdefault(s['ep'], []).append(_shown_span(s, d_, is_hold=(beats_i >= 2)))
    return on


def _unused_piece(s, d, on, uses, max_uses=4, gap=2.0, min_len=2.5):
    if uses.get((s['ep'], s.get('orig', s['s'])), 0) >= max_uses:
        return None
    if DROP_STYLE and (s['e'] - s['s'] <= min_len or not _fight_eligible(s)):
        return None
    spans = on.get(s['ep'], [])
    free_ts = [
        t for t in action_check.ordered_slice_offsets(s['s'], s['e'], d, s.get('pk_t'), step=0.25)
        if all(t + d <= x - gap or t >= y + gap for x, y in spans)
    ]
    if not free_ts:
        return None
    if action_check.is_enabled():
        try:
            probe_ts = free_ts[:5]
            lt_list = [round(min(s['e'] - 0.05, t + 0.12), 3) for t in probe_ts]
            mt_list = [round(min(s['e'] - 0.05, t + 0.55 * min(max(0.0, s['e'] - s['s']), d)), 3) for t in probe_ts]
            scored = action_check.score_frames(SRC(s['ep']), lt_list + mt_list)
            smap = {(s['ep'], tk): rv for tk, rv in zip(lt_list + mt_list, scored) if rv is not None}
            for t in probe_ts:
                if _shot_slice_clean(s, t, d, scores_map=smap):
                    return dict(s, s=round(t, 3), e=round(t + d, 3), orig=s.get('orig', s['s']), _sliced=True)
            return None
        except Exception:
            pass
    t0 = free_ts[0]
    return dict(s, s=round(t0, 3), e=round(t0 + d, 3), orig=s.get('orig', s['s']), _sliced=True)


if len(assign) < n:                                                   # small pool: never show the same footage twice
    print(f'pool short ({len(assign)}/{n}), filling with non-overlapping combat slices', flush=True)
    sd = lambda i: (tmpl[i][1] - tmpl[i][0]) * P
    on = _track_on()
    free = lambda ep, a, b: all(b <= x - 0.3 or a >= y + 0.3 for x, y in on.get(ep, []))
    near = sorted((s for s in ep_all if id(s) not in taken and all(id(s) != id(p) for p in pool)),
                  key=lambda s: abs((s['s'] + s['e']) / 2 - (float(INCLUDE.rsplit('|', 2)[1]) if INCLUDE else s['s'])))
    MAX_USES = int(os.environ.get('DROP_MAX_USES', 4 if DROP_STYLE else 99))
    uses = {}
    for s in assign.values():
        uses[(s['ep'], s.get('orig', s['s']))] = uses.get((s['ep'], s.get('orig', s['s'])), 0) + 1
    if FIN is not None:                                               # the finisher is never shown before the end
        uses[(FIN['ep'], FIN.get('orig', FIN['s']))] = 10 ** 6
    budget = len([x for x in range(n) if x not in assign]) if DROP_STYLE else 10 ** 9
    if DROP_STYLE and not PRO_CUT:
        m_, total_ = len(assign), tmpl[-1][1] - tmpl[0][0]
        hold = 3 if 3 * P <= 1.2 and m_ * 2 < total_ and m_ / max(1, -(-total_ // 2)) < 0.85 else 2
        budget = max(budget, -(-total_ // hold) - m_)
    for _pass_gap, _pass_min_len, _pass_max_uses in ((2.0, 2.5, MAX_USES), (0.6, 1.2, MAX_USES + 2)):
        for i in [x for x in range(n) if x not in assign]:
            d = sd(i); got = None
            if budget <= 0:
                break
            _want_hold = tmpl[i][1] - tmpl[i][0] >= 2
            _cands_u = sorted(pool, key=lambda s: (1 if (not _want_hold or _hold_eligible(s)) else 0, s['impact']), reverse=True)
            for s in _cands_u:
                if DROP_STYLE:
                    got = _unused_piece(s, d, on, uses, max_uses=_pass_max_uses, gap=_pass_gap, min_len=_pass_min_len)
                elif uses.get((s['ep'], s.get('orig', s['s'])), 0) < MAX_USES:
                    spans_ = on.get(s['ep'], [])
                    t = s['s']
                    while t + d <= s['e'] + 1e-6:
                        if all(t + d <= x - 0.3 or t >= y + 0.3 for x, y in spans_):
                            got = dict(s, s=round(t, 3), e=round(t + d, 3), orig=s.get('orig', s['s']), _sliced=True); break
                        t += 0.25
                if got:
                    uses[(s['ep'], s.get('orig', s['s']))] = uses.get((s['ep'], s.get('orig', s['s'])), 0) + 1
                    break
            if got is None and not CHAR_NAME and not DROP_STYLE:
                for s in near:
                    if id(s) not in taken and s['e'] - s['s'] >= min(d * 0.6, 2.0) and free(s['ep'], s['s'], s['e']):
                        got = s; taken.add(id(s))
                        _lo = min((p['impact'] for p in pool), default=0.0)
                        for k_, v_ in (('impact', _lo), ('calm', 0.0)):
                            got.setdefault(k_, v_)
                        break
            if got is not None:
                assign[i] = got; on.setdefault(got['ep'], []).append(_shown_span(got, d, is_hold=_want_hold)); budget -= 1
    miss = [x for x in range(n) if x not in assign]
    if miss and DROP_STYLE:                                           # still short: trim unassigned slots cleanly (NEVER exceed _max_hb_f)
        _max_hb_f = max(1, min(4, int(np.floor((float(os.environ.get('DROP_HOLD_MAX', 2.0)) - 0.02) / P))))
        print(f'drop style: {len(miss)} unassigned beat slots, packing assigned cuts within {_max_hb_f} beats', flush=True)
        _kept_idx = sorted(assign)
        new_t, new_a = [], {}
        _cur_b = tmpl[0][0]
        for _pos, i in enumerate(_kept_idx):
            _is_last = (_pos == len(_kept_idx) - 1)
            _orig_len = tmpl[i][1] - tmpl[i][0]
            _len_b = _orig_len if _is_last else min(_max_hb_f, _orig_len)
            new_t.append((_cur_b, _cur_b + _len_b))
            new_a[len(new_t) - 1] = assign[i]
            _cur_b += _len_b
        tmpl = new_t; assign = new_a; n = len(tmpl)
        second_drop = next((i for i, (a, b) in enumerate(tmpl) if a == 113), None)
        miss = []
    if miss:                                                          # 3. non-drop fallback: let the previous cut run longer
        print('merging', len(miss), 'beats into the cut before them', flush=True)
        new_t, new_a = [], {}
        for i in range(n):
            if i in assign:
                new_t.append(list(tmpl[i])); new_a[len(new_t) - 1] = assign[i]
            elif new_t:
                new_t[-1][1] = tmpl[i][1]
        tmpl = [tuple(x) for x in new_t]; assign = new_a; n = len(tmpl)
        second_drop = next((i for i, (a, b) in enumerate(tmpl) if a == 113), None)
if len(assign) < n:
    sys.exit(f'not enough shots ({len(assign)}/{n})')
if DROP_STYLE and action_check.is_enabled() and any(_fight_eligible(s) for s in pool):
    # Ensure non-final >=2-beat holds use top-20% action shots; split excess holds into 1-beat cuts
    _on_h = _track_on()
    _uses_h = {}
    for _s in assign.values():
        _uses_h[(_s['ep'], _s.get('orig', _s['s']))] = _uses_h.get((_s['ep'], _s.get('orig', _s['s'])), 0) + 1
    _new_t, _new_a, _split_cnt = [], {}, 0
    for i in range(n):
        a, b = tmpl[i]
        s = assign[i]
        if i < n - 1 and (b - a) >= 2 and (not _hold_eligible(s) or s.get('_clean_hold') is False):
            _swap_j = next((j for j in range(n - 1) if (tmpl[j][1] - tmpl[j][0]) < 2 and _hold_eligible(assign[j]) and assign[j].get('_clean_hold') is not False), None)
            if _swap_j is not None:
                assign[i], assign[_swap_j] = assign[_swap_j], assign[i]
                s = assign[i]
        if i < n - 1 and (b - a) >= 2 and (not _hold_eligible(s) or s.get('_clean_hold') is False):
            _fillers = []
            for _bt_k in range(a + 1, b):
                _pick = next((x for x in sorted(pool, key=lambda z_: -z_['impact'])
                              if id(x) not in taken and _fight_eligible(x) and x['e'] - x['s'] >= P * 0.5), None)
                if _pick is not None:
                    taken.add(id(_pick))
                else:
                    for x in sorted(pool, key=lambda z_: -z_['impact']):
                        if x is not FIN:
                            _pick = _unused_piece(x, P, _on_h, _uses_h, max_uses=4, gap=2.0)
                            if _pick is not None:
                                _uses_h[(x['ep'], x.get('orig', x['s']))] = _uses_h.get((x['ep'], x.get('orig', x['s'])), 0) + 1
                                _on_h.setdefault(_pick['ep'], []).append(_shown_span(_pick, P))
                                break
                if _pick is not None:
                    _fillers.append((_bt_k, _pick))
            if len(_fillers) == (b - a - 1):
                _new_t.append((a, a + 1)); _new_a[len(_new_t) - 1] = s
                for _bt_k, _pk in _fillers:
                    _new_t.append((_bt_k, _bt_k + 1)); _new_a[len(_new_t) - 1] = _pk
                _split_cnt += 1
                continue
        _new_t.append((a, b)); _new_a[len(_new_t) - 1] = assign[i]
    if _split_cnt:
        tmpl, assign, n = _new_t, _new_a, len(_new_t)
        second_drop = next((i for i, (a, b) in enumerate(tmpl) if a == 113), None)
        print(f'drop style: split {_split_cnt} non-top-20% holds into 1-beat cuts', flush=True)
    # Enforce >= 80% of cuts above ep p70 act
    _p70_share = sum(_fight_eligible(assign[i]) for i in range(n)) / max(1, n)
    if _p70_share < 0.80:
        _on_p = _track_on()
        _uses_p = {}
        for _s in assign.values():
            _uses_p[(_s['ep'], _s.get('orig', _s['s']))] = _uses_p.get((_s['ep'], _s.get('orig', _s['s'])), 0) + 1
        _weak_idx = sorted([i for i in range(n) if not _fight_eligible(assign[i])], key=lambda i: assign[i].get('act', 0.0))
        _rep = 0
        for i in _weak_idx:
            if sum(_fight_eligible(assign[k_]) for k_ in range(n)) / max(1, n) >= 0.80:
                break
            d_ = (tmpl[i][1] - tmpl[i][0]) * P
            _want_h = (i < n - 1 and tmpl[i][1] - tmpl[i][0] >= 2)
            _cand = next((x for x in sorted(pool, key=lambda z_: -z_['impact'])
                          if id(x) not in taken and (_hold_eligible(x) if _want_h else _fight_eligible(x))), None)
            if _cand is not None:
                taken.add(id(_cand))
            else:
                for x in sorted(pool, key=lambda z_: -z_['impact']):
                    if x is not FIN and (not _want_h or _hold_eligible(x)):
                        _cand = _unused_piece(x, d_, _on_p, _uses_p, max_uses=4, gap=2.0)
                        if _cand is not None:
                            _uses_p[(x['ep'], x.get('orig', x['s']))] = _uses_p.get((x['ep'], x.get('orig', x['s'])), 0) + 1
                            _on_p.setdefault(_cand['ep'], []).append(_shown_span(_cand, d_))
                            break
            if _cand is not None:
                assign[i] = _cand; _rep += 1
        print(f'drop style: upgraded {_rep} cuts to > ep p70 ({sum(_fight_eligible(assign[k_]) for k_ in range(n))}/{n} = '
              f'{sum(_fight_eligible(assign[k_]) for k_ in range(n)) / max(1, n):.0%})', flush=True)
_hold_ok_swap = lambda i, j: (
    (not DROP_STYLE or (tmpl[i][1] - tmpl[i][0] < 2) or (_hold_eligible(assign[j]) and assign[j].get('_clean_hold') is not False))
    and (not DROP_STYLE or (tmpl[j][1] - tmpl[j][0] < 2) or (_hold_eligible(assign[i]) and assign[i].get('_clean_hold') is not False))
)
if DROP_STYLE and n > 3:                                              # pieces of one long shot never sit within 8 cuts of each other
    near_ = lambda x, y: x['ep'] == y['ep'] and x['s'] < y['e'] + 6 and y['s'] < x['e'] + 6   # (reads as a frozen hold / a repeat)
    SPACE = int(os.environ.get('DROP_REPEAT_SPACE', 8))
    clash = lambda shot, pos, skip: any(near_(shot, assign[x]) for x in range(pos - SPACE, pos + SPACE + 1)
                                        if 0 <= x < n and x != pos and x not in skip)
    for i in range(2, n - 1):
        if any(near_(assign[i], assign[x]) for x in range(max(0, i - SPACE), i)):
            for j in list(range(i + 1, n - 1)) + list(range(1, i - 1)):
                if _hold_ok_swap(i, j) and not clash(assign[j], i, {i, j}) and not clash(assign[i], j, {i, j}):
                    assign[i], assign[j] = assign[j], assign[i]; break
    rep = sum(1 for i in range(1, n) if any(near_(assign[i], assign[x]) for x in range(max(0, i - SPACE), i)))
    print(f'drop style: {len({(s_["ep"], s_.get("orig", s_["s"])) for s_ in assign.values()})} distinct shots for {n} cuts, '
          f'{rep} cuts still within {SPACE} of a piece of the same shot', flush=True)
if DROP_STYLE and n > 2:                                              # end on the finisher, not on whatever came last
    fin = next((i for i in range(n) if FIN is not None and assign[i] is FIN), None)
    if fin is None:
        fin = max(range(1, n), key=lambda i: assign[i]['impact'])
    if fin != n - 1:
        assign[fin], assign[n - 1] = assign[n - 1], assign[fin]
    _f = assign[n - 1]
    _seen = sum(1 for i in range(n - 1) if (assign[i]['ep'], assign[i].get('orig', assign[i]['s'])) == (_f['ep'], _f.get('orig', _f['s'])))
    print(f"drop style: finisher {_f['ep']} {_f['s']:.1f}s impact {_f['impact']:.3f} act={_f.get('act', 0.0):+.3f} hero={_f.get('hero', 0.0):+.3f} (top of pool "
          f"{max(s['impact'] for s in pool):.3f}), shown earlier {_seen}x", flush=True)
if DROP_STYLE:
    _d = len({(s_['ep'], s_.get('orig', s_["s"])) for s_ in assign.values()})
    print(f'drop style: distinct shots per cut {_d}/{n} = {_d / max(1, n):.0%} (target >= 85%), impact gate p{purity_pct:.0f}', flush=True)
impact_cut = np.percentile([s['impact'] for s in pool], 85)
if DROP_STYLE and PRO_CUT and n > 4:                                  # shot flow: two look-alike frames back to back read as a
    _th = lambda x: np.asarray(x.get('thumb') or [[0]], np.float32).ravel()   # jump cut; swap the second with a later, different one
    def _alike(x, y_):
        a_, b_ = _th(x), _th(y_)
        if a_.size != b_.size or a_.size < 4:
            return False
        a_, b_ = a_ - a_.mean(), b_ - b_.mean()
        return float((a_ @ b_) / (np.linalg.norm(a_) * np.linalg.norm(b_) + 1e-6)) > 0.88
    _sw = 0
    for i in range(1, n - 1):
        if _alike(assign[i - 1], assign[i]):
            for j in range(i + 1, n - 1):
                if _hold_ok_swap(i, j) and not _alike(assign[i - 1], assign[j]) and not _alike(assign[j], assign[i + 1] if i + 1 != j else assign[i]):
                    assign[i], assign[j] = assign[j], assign[i]; _sw += 1; break
    print(f'pro cut: shot flow swapped {_sw} look-alike neighbours', flush=True)


def action_x(ep, st, dur):
    """where the action is across the 16:9 frame (0..1), from motion energy per column: the 9:16 window follows it"""
    try:
        raw_ = sh_bytes(['ffmpeg', '-nostdin', '-v', 'error', '-ss', f'{max(0, st):.3f}', '-t', f'{max(0.2, dur):.3f}', '-i', SRC(ep),
                         '-vf', 'fps=12,scale=96:54,format=gray', '-f', 'rawvideo', '-'])
        g_ = np.frombuffer(raw_, np.uint8).reshape(-1, 54, 96).astype(np.float32)
        if len(g_) < 2:
            return 0.5
        w_ = np.abs(np.diff(g_, axis=0)).sum(axis=(0, 1)) + 0.25 * g_.std(axis=0).sum(axis=0)
        w_ = np.convolve(w_, np.ones(9) / 9, mode='same')
        c_ = float((np.arange(96) * w_).sum() / max(1e-6, w_.sum())) / 95
        return 0.5 + 0.85 * (c_ - 0.5)                                # lean toward the centre: never chase noise to the edge
    except Exception:
        return 0.5

# ---------------------------------------------------------------- 7. render
fr = lambda j: round((j - START_BEAT) * P * FPS)
drop_i = next(i for i, (a, b) in enumerate(tmpl) if a == DROP_BEAT)
kinds = default_transition_pattern(n, drop_i)
ACCENTS = os.environ.get('PRO_FX_ACCENTS', '1') != '0'
if DROP_STYLE and PRO_CUT:                                            # 4PZ0L5f8vmE beat transitions + musical phrasing inside REF bloom grade
    kinds = []
    for b_ in range(1, n):
        a_ = tmpl[b_][0]
        _pair_ok = (tmpl[b_ - 1][1] - tmpl[b_ - 1][0]) * P >= 0.36 and (tmpl[b_][1] - tmpl[b_][0]) * P >= 0.36
        if b_ == drop_i:
            kinds.append('flash')
        elif ACCENTS and _pair_ok and b_ > drop_i and (a_ - DROP_BEAT) % 16 == 0:
            kinds.append('slash' if BEAT_FIX else 'zoom')             # phrase climax: slash wipe (BEAT_FIX) / zoom through
        elif ACCENTS and _pair_ok and b_ > drop_i and (a_ - DROP_BEAT) % 8 == 0:
            kinds.append('whip')                                      # half-phrase: directional whip slide
        elif ACCENTS and b_ > drop_i and (b_ - drop_i) % 6 == 3 and (tmpl[b_][1] - tmpl[b_][0]) == 1:
            kinds.append('tear' if BEAT_FIX else 'glitch')            # Glitch Tear (BEAT_FIX) / crisp RGB pop on fast cut
        elif ACCENTS and (tmpl[b_][1] - tmpl[b_][0]) == 1 and (not BEAT_FIX or b_ == drop_i or (a_ - DROP_BEAT) % 8 == 0):
            kinds.append('punch')                                     # punchy zoom snap on every beat cut (BEAT_FIX: accents only, no per-beat pump)
        elif REF:
            kinds.append('cut')
        else:
            kinds.append('cut')
if second_drop:
    kinds[second_drop - 1] = 'slam' if BEAT_FIX else 'flash'
fxl = pair_transitions(n, kinds)
if DROP_STYLE:                                                        # the drop: 3-stage flash + punch-in on the very first cut
    for f_ in ('flash', 'punch'):
        if f_ not in fxl[drop_i]:
            fxl[drop_i].append(f_)
    heavy_cut = float(np.percentile([assign[i].get('peak', 0) for i in range(n)], 65))   # heavy hits: top third by peak motion
    slow_cut = float(np.percentile([assign[i]['impact'] for i in range(n)], 60))         # 2-beat holds on strong shots: slow-mo
    _hits = [beat_hit(a_) for a_, _ in tmpl]
    _hit_hi, _hit_mid = float(np.percentile(_hits, 80)), float(np.percentile(_hits, 55))
    if PRO_CUT:
        heavy_cut = float(np.percentile([assign[i].get('peak', 0) for i in range(n)], 50))
REF_GRADE = ("eq=contrast=1.16:saturation=1.28:gamma=0.95:brightness=-0.01,format=gbrp,"   # deep blacks, rich colour (RGB for the blend)
             "split[rg0][rg1];[rg1]curves=all='0/0 0.62/0.03 1/1',gblur=sigma=22[rgh];"  # highlights only, blurred:
             "[rg0][rgh]blend=all_mode=screen:all_opacity=0.45,"                          # halation / bloom
             "unsharp=5:5:0.45:5:5:0,vignette=PI/6,format=yuv420p")
os.makedirs('segfx', exist_ok=True)
_face_cv = None; _charvis_mod = None
if CHAR_LOCK and CHAR_NAME:                             # step 2: centre punches/zooms on the verified face, not the action centroid
    try:
        import charvis as _charvis_mod
        _face_cv = _charvis_mod.get(CHAR_NAME, os.environ.get('CHAR_SERIES', ''))
    except Exception as _ex:
        print(f'CHAR_LOCK face centring unavailable ({_ex}); using action centre', flush=True)
_prev_shot_key = None; _prev_cx = None                   # BEAT_FIX slice continuity (same source shot, consecutive cuts)
_accent = 'FF3355'; _stamp = ''; _stamp_font = ''        # BEAT_FIX motion graphics: per-character accent + name stamp
if BEAT_FIX:
    import hashlib as _hl
    _palette = ['FF3355', 'FF3B5C', '33D6FF', 'FFC533', 'B266FF', '3DFF7A']
    _accent = _palette[int(_hl.md5((CHAR_NAME or 'gojo').encode()).hexdigest(), 16) % len(_palette)]
    _stamp = (CHAR_NAME or '').replace("'", '').replace(':', '').replace('\\', '').strip().title()
    for _p in ('/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.otf', '/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf'):
        if os.path.exists(_p):
            _stamp_font = _p; break
jobs, plan = [], []
_rendered_spans = {}
for _ex_ep, _ex_a, _ex_b in EXCLUDE:
    _rendered_spans.setdefault(_ex_ep, []).append((float(_ex_a), float(_ex_b)))
for k_, (a, b) in enumerate(tmpl):
    s = assign[k_]
    nf = fr(b) - fr(a); dur = nf / FPS
    fx = list(fxl[k_])
    if DROP_STYLE and REF:                                            # combine 4PZ0L5f8vmE impact energy + REF holds/bloom/white-out
        hit_ = beat_hit(a)
        if k_ == drop_i or (hit_ >= _hit_hi and s.get('peak', 0) >= heavy_cut):
            if 'flash' not in fx:
                fx.append('flash')
            if 'punch' not in fx:
                fx.append('punch')
            if ACCENTS and 'shake' not in fx:
                fx.append('shake')                                    # visceral impact hit on drop and heaviest clashes
        elif (hit_ >= _hit_mid or (ACCENTS and b - a == 1)) and 'punch' not in fx and 'zoom_in' not in fx and 'whip_in' not in fx:
            fx.append('punch')
        if ACCENTS and (b - a >= 2 or dur >= 0.50) and k_ != n - 1 and 'pulse' not in fx:
            fx.append('pulse')                                        # subtle beat pulse so cuts thump with the bass
        if b - a >= 2 and s['impact'] >= slow_cut and k_ != n - 1:
            fx.append('ramp')                                         # velocity ramp into the hit
        elif b - a >= 3 or k_ == n - 1:
            fx.append('drift')                                        # slow push-in on the long holds and the final image
    elif DROP_STYLE and PRO_CUT:                                      # accents follow the song, not a fixed pattern
        hit_ = beat_hit(a)
        if k_ == drop_i or (hit_ >= _hit_hi and s.get('peak', 0) >= heavy_cut):
            fx.append('shake')                                        # camera shake only where music AND picture hit hard
        elif hit_ >= _hit_mid and 'punch' not in fx and 'zoom_in' not in fx and 'whip_in' not in fx:
            fx.append('punch')                                        # a small zoom punch on the strong beats
        if b - a >= 2 and s['impact'] >= slow_cut and k_ != n - 1:
            fx.append('ramp')                                         # 2-beat hold on a strong shot: velocity ramp into the hit
    elif DROP_STYLE:                                                  # pulse on every beat, shake + RGB split on the heavy hits
        fx.append('pulse')
        if k_ == drop_i or s.get('peak', 0) >= heavy_cut:
            fx.append('shake')
        if k_ != drop_i and (a - DROP_BEAT) % 8 == 0 and 'flash' not in fx:   # a flash on every other bar marks the phrase
            fx.append('flash')
        if b - a >= 2 and s['impact'] >= slow_cut and k_ != n - 1:
            fx.append('slowmo')
    elif a < DROP_BEAT or 109 <= a < 113:
        fx.append('drift')
    elif b - a >= 2:
        fx.append('pulse')
    if not DROP_STYLE and s['impact'] >= impact_cut and a >= DROP_BEAT:
        fx.append('shake')
    L = s['e'] - s['s']; spd = 1.0; ramp_ = None; cx_ = 0.5
    if s.get('_sliced'):
        fx = [x_ for x_ in fx if x_ != 'ramp']
    pk_ = min(max(s.get('pk_t', (s['s'] + s['e']) / 2), s['s']), s['e'])
    if (not s.get('_sliced')) and DROP_STYLE and PRO_CUT and 'ramp' in fx and dur > P * 1.5:
        # velocity edit: rush the wind-up so the hit lands exactly on the NEXT beat, then hold it at ~0.3x for the rest
        u1 = min(pk_ - s['s'], 3.0 * P)                                # source before the hit we can use
        f_ = u1 / P                                                    # rush speed that spends one beat on it
        if f_ >= 1.3:
            need_ = u1 + (dur - P) * 0.3
            if s['e'] - (pk_ - u1) >= need_:
                st = pk_ - u1; ramp_ = (u1, f_, 0.3)
    if ramp_ is not None:
        pass
    elif s.get('_sliced') and L >= dur:
        st = s['s']
    elif k_ == n - 1 and '_fin_st' in s and L >= dur:
        st = min(max(s['_fin_st'], s['s']), s['e'] - dur)
    elif DROP_STYLE and PRO_CUT and L >= dur:                         # cut on the action: the hit lands just after the cut (on
        lead = min(0.08, dur * 0.3)                                   # the beat), not wherever the middle of the shot happens to be
        st = min(max(pk_ - lead, s['s']), s['e'] - dur)
    elif 'slowmo' in fx and L >= dur * 0.6:                             # 0.6x: the hit lands, then the next cut snaps back
        spd = 0.6; st = s['s'] + (L - dur * 0.6) / 2
    elif L >= dur:
        st = s['s'] + (L - dur) / 2
    else:
        st = s['s']; spd = max(0.5, L / dur)
    _play_d = (b - a) * P * spd
    _used_here = _rendered_spans.get(s['ep'], [])
    _has_ov = lambda st_: any(min(st_ + _play_d, u_[1]) - max(st_, u_[0]) > 0.15 for u_ in _used_here)
    if _has_ov(st):
        if ramp_ is not None:
            ramp_ = None; fx = [x_ for x_ in fx if x_ != 'ramp']
            st = s['s'] if s.get('_sliced') else (min(max(pk_ - min(0.08, dur * 0.3), s['s']), s['e'] - dur) if L >= dur else s['s'])
        if _has_ov(st) and L >= _play_d:
            _t_try = s['s']
            while _t_try + _play_d <= s['e'] + 1e-6:
                if not _has_ov(_t_try):
                    st = round(_t_try, 3); break
                _t_try += 0.2
    _prior_spans = list(_rendered_spans.get(s['ep'], []))
    if action_check.is_enabled() and L >= dur + 0.06 and ramp_ is None:
        # Avoid starting any cut on empty rooms/sky, dangling limbs, or chibi gags before action enters.
        try:
            _has_prev_ov = lambda st_: any(min(st_ + _play_d, u_[1]) - max(st_, u_[0]) > 0.15 for u_ in _prior_spans)
            _step = max(0.06, (L - dur) / 4.0)
            _cand_sts = [round(min(s['e'] - dur, s['s'] + i_ * _step), 3) for i_ in range(5)]
            if round(st, 3) not in _cand_sts:
                _cand_sts.insert(0, round(st, 3))
            _cand_sts = [c_ for c_ in dict.fromkeys(_cand_sts) if c_ >= s['s'] and c_ + dur <= s['e'] + 1e-4 and (c_ == round(st, 3) or not _has_prev_ov(c_))]
            _lead_ts = [min(s['e'] - 0.05, c_ + 0.12) for c_ in _cand_sts]
            _mid_ts = [min(s['e'] - 0.05, c_ + 0.55 * dur) for c_ in _cand_sts]
            _sc_l = action_check.score_frames(SRC(s['ep']), _lead_ts)
            _sc_m = action_check.score_frames(SRC(s['ep']), _mid_ts)
            _bad0_l = _sc_l and _sc_l[0] and (
                _sc_l[0].get('card')
                or _sc_l[0].get('ban_kind') in _FIN_BAD_BANS
                or float(_sc_l[0].get('hero', 0.0)) < -0.02
            )
            _bad0_m = _sc_m and _sc_m[0] and (
                _sc_m[0].get('card')
                or _sc_m[0].get('ban_kind') in _FIN_BAD_BANS
            )
            if _bad0_l or _bad0_m:
                _best_c, _best_val = st, -999.0
                for _ci, _cs in enumerate(_cand_sts):
                    _rl, _rm = _sc_l[_ci], _sc_m[_ci]
                    if not _rl or _rl.get('card') or _rl.get('ban_kind') in _FIN_BAD_BANS:
                        continue
                    if _rm and (_rm.get('card') or _rm.get('ban_kind') in _FIN_BAD_BANS):
                        continue
                    _v = float(_rl.get('hero', 0.0)) + 0.7 * float(_rl.get('act', 0.0))
                    if _rm:
                        _v += 0.6 * float(_rm.get('hero', 0.0)) + 0.4 * float(_rm.get('act', 0.0))
                    if _v > _best_val:
                        _best_val, _best_c = _v, _cs
                if _best_c != st and _best_val > -900.0:
                    st = _best_c
        except Exception:
            pass
    _rendered_spans.setdefault(s['ep'], []).append((st, st + _play_d))
    if BEAT_FIX:                                        # templates by musical strength: Drop Slam / heavy-hit burst+freeze / slow-shot spin
        if k_ == drop_i:
            for _f in ('burst', 'border', 'slam'):
                if _f not in fx: fx.append(_f)
        elif s.get('peak', 0) >= globals().get('heavy_cut', 9e9):
            for _f in ('burst', 'freeze'):
                if _f not in fx: fx.append(_f)
        if (b - a) >= 3 and s['impact'] >= globals().get('slow_cut', 9e9) and k_ != n - 1 and 'spin_in' not in fx:
            fx.append('spin_in')
    _shot_key = (s['ep'], round(float(s['s']), 3), round(float(s['e']), 3))
    _same_slice = BEAT_FIX and _shot_key == _prev_shot_key
    if _same_slice:
        fx = strip_reset_fx(fx)                         # same shot continuing: no zoom/shake reset bounce
    if DROP_STYLE and PRO_CUT and H > W:
        if _same_slice and _prev_cx is not None:
            cx_ = _prev_cx                              # keep the previous slice's centre: no reframing jump
        else:
            cx_ = action_x(s['ep'], st, dur * (spd if ramp_ is None else 1.0))
            if CHAR_LOCK and _face_cv is not None and ramp_ is None:
                try:
                    _src_dur = dur * spd
                    _centers = [_c for _c in (_face_cv.face_center(SRC(s['ep']), st + _f * _src_dur) for _f in (0.18, 0.5, 0.82)) if _c is not None]
                    if len(_centers) >= 2:
                        cx_ = _charvis_mod.clamp_cx(float(np.median(_centers)))
                except Exception:
                    pass                                # any face trouble: keep the action centre
    _prev_shot_key = _shot_key; _prev_cx = cx_
    vf = build_shot_fx(dur, W, H, fx, beat=P, speed=spd, cx=cx_, ramp=ramp_, accent=_accent,
                       stamp_text=(_stamp if 'slam' in fx else ''), stamp_font=_stamp_font)
    vf += (',' + REF_GRADE) if REF else ',eq=contrast=1.08:saturation=1.12:gamma=0.97,vignette=PI/5' if PRO_CUT else ',eq=contrast=1.12:saturation=1.18:gamma=0.97,vignette=PI/5'
    if k_ == n - 1 and DROP_STYLE and REF:                            # the last image blows out to white, like the reference
        pass                                                          # white-out added on the whole edit at the mux (see below)
    elif k_ == n - 1 and DROP_STYLE and PRO_CUT:
        pass                                                          # no fade to black: a hard last cut loops back into the talk
    elif k_ == n - 1:
        fd = min(0.6, dur * 0.5); vf += f',fade=out:st={max(0.0, dur - fd):.2f}:d={fd:.2f}'
    plan.append(dict(beats=[a, b], ep=s['ep'], start=round(st, 3), dur=round(dur, 3), fx=fx, speed=round(spd, 3), cx=round(cx_, 3), ramp=ramp_,
                     act=round(float(s.get('act', 0.0)), 4), hero=round(float(s.get('hero', 0.0)), 4),
                     ep_act_p70=round(float(s.get('ep_act_p70', 0.0)), 4),
                     ep_act_p80=round(float(s.get('ep_act_p80', 0.0)), 4), card=bool(s.get('card', False)),
                     ban_drop=s.get('ban_drop'), ban_kind=s.get('ban_kind') or ''))
    jobs.append(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', f'{st:.3f}', '-i', SRC(s['ep']), '-an',
                 '-vf', vf, '-frames:v', str(nf), '-r', str(FPS), '-fps_mode', 'cfr',
                 '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', f'segfx/{k_:03d}.mp4'])
json.dump(dict(pick=PICK, anime=series, song=song, episodes=eps, tempo=tempo, song_start=song_start, drop_t=drop_t,
               style='drop' if DROP_STYLE else 'template', impact_pct=purity_pct, character=CHAR_NAME, plan=plan),
          open('work/edit_plan.json', 'w'), indent=1)
_cz_path = 'work/credit_zones.json'
try:
    _cz = json.load(open(_cz_path)) if os.path.exists(_cz_path) else {}
except Exception:
    _cz = {}
for _e in set(eps) | {p['ep'] for p in plan}:
    _zs = list(_cz.get(_e) or [])
    _op_z = hist.get('openings2', {}).get(_e) or []
    if _op_z and not isinstance(_op_z[0], list):
        _op_z = [_op_z]
    for _z in _op_z:
        if _z not in _zs:
            _zs.append(_z)
    for _ce, _ca, _cb in CREDITS:
        if _ce == _e:
            _zpair = [float(_ca), float(_cb)]
            if _zpair not in _zs:
                _zs.append(_zpair)
    _cz[_e] = _zs
json.dump(_cz, open(_cz_path, 'w'), indent=1)


def run(c):
    for _ in range(2):
        r = subprocess.run(c, capture_output=True, text=True)
        if r.returncode == 0:
            return
    raise RuntimeError(c[-1] + r.stderr[-800:])


with ThreadPoolExecutor(os.cpu_count() or 2) as ex:
    list(ex.map(run, jobs))
open('segfx/list.txt', 'w').write(''.join(f"file '{i:03d}.mp4'\n" for i in range(n)))
os.makedirs('../out', exist_ok=True)
name = OUT_NAME or (re.sub(r'[^A-Za-z0-9]+', '_', title.title()) + f'_AMV_{song}')
total = fr(tmpl[-1][1]) / FPS
sh(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', 'segfx/list.txt', '-c', 'copy', 'work/video.mp4'])
sh(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', 'work/video.mp4', '-ss', f'{song_start:.3f}', '-i', song_path,
    '-map', '0:v', '-map', '1:a',
    *(['-vf', f'fade=out:st={max(0.0, total - 0.7):.2f}:d=0.7:color=white', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '17',
       '-pix_fmt', 'yuv420p'] if DROP_STYLE and REF else ['-c:v', 'copy']),   # the final image blows out to white
    '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-ac', '2',
    '-af', (f'apad,afade=t=out:st={total - 0.35:.2f}:d=0.35' if DROP_STYLE and PRO_CUT else f'afade=t=out:st={total - 1.2:.2f}:d=1.2'),
    *(['-t', f'{total:.3f}'] if DROP_STYLE and PRO_CUT else ['-shortest']), '-movflags', '+faststart', f'../out/{name}.mp4'])
print('wrote', f'out/{name}.mp4', flush=True)

# ---------------------------------------------------------------- history
hist['songs'][song] = hist['songs'].get(song, 0) + 1
hist['last_song'] = song
for e in eps:
    hist['episodes'][e] = hist['episodes'].get(e, 0) + 1
hist['series'][series] = hist['series'].get(series, 0) + 1
hist['known'] = sorted(set(hist.get('known', [])) | set(EPISODES))
hist['shots'] += [dict(ep=p['ep'], s=p['start']) for p in plan]
hist['shots'] = hist['shots'][-3000:]
hist['runs'].append(dict(time=time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime()), pick=PICK, series=series, song=song, episodes=eps, file=f'{name}.mp4'))
json.dump(hist, open(HIST_PATH, 'w'), indent=1)
