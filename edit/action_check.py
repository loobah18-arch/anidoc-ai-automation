"""CLIP fight-ness and card/non-action shot check (ViT-B-32 via charvis.model()).

Embeds 1 to 2 frames per shot (at 35% and 70% of the shot, or 50% for very short shots)
and computes:
    act = max cosine similarity to ACTION prompts - max cosine similarity to NON-ACTION prompts

Frames below CARD_MAX (default -0.06) are text cards, title logos, credits, or flat
screens and are excluded everywhere (drop edit and talk cutaways).
"""
import hashlib
import json
import os
import subprocess
import sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

ACTION_PROMPTS = [
    'a dynamic anime sword or weapon slash with motion trails',
    'a glowing anime energy blast or cursed technique impact',
    'an explosive combat clash with sparks, shockwaves and flying debris',
    'a high-speed anime punch, kick or mid-air lunge attack',
    'an anime battle technique unleashing fire, water, lightning or aura',
    'an anime fighter charging forward through the air to strike',
    'a dramatic close-up of an anime fighter powering up with fierce glowing eyes',
]

NON_ACTION_PROMPTS = [
    'two characters calmly talking',
    'a character standing still',
    'a character standing with arms crossed staring calmly',
    'a landscape with no people',
    'a close-up of a character eating or smiling',
    'a comedic anime gag scene or chibi cartoon face',
    'a goofy cartoon chibi anime character with stubby limbs, wide blank eyes or comical pose',
    'a wounded character lying motionless on the ground',
    'a wide shot with a tiny distant figure in empty sky or ground',
    'a dark blank frame or title card',
    'a screen of japanese text',
    'vertical japanese writing over a blue sky',
    'a big japanese title logo on a yellow background',
    'an episode title card',
    'staff credits text over a dark background',
    'an empty building interior or staircase',
    'an empty wooden room, tatami floor, hallway or interior wall with almost no person visible',
    'a character sitting by a campfire',
    'a group standing and listening',
    'a close-up of a hand',
    'a close-up of feet, shoes or lower legs',
    'a person seen from behind on a sofa',
    'a plain bright yellow screen',
]

# Post-drop visual bans (scored from the same image embeddings at negligible cost).
BAN_PROMPTS = {
    'hand': 'a close-up of a hand or fingers gripping a weapon hilt without fighting',
    'limb': 'a close-up or framing focused on feet, shoes, sandals, boots or dangling legs without faces',
    'back': 'a character seen purely from behind or the back of a head',
    'scenery': 'an empty landscape, beach or scenery with no prominent character',
    'room': 'an empty wooden room, tatami floor, shoji screen, dark corridor or wall with almost no person visible',
    'distant': 'a very wide shot with a tiny distant dot figure in empty sky or sand',
    'aftermath': 'an injured character lying motionless or slumped in blood on the floor',
    'pose': 'a character standing still facing the camera without aura or combat motion',
    'crying': 'a close-up of a character crying with tears',
    'clutter': 'a dark muddy blurry frame of unreadable shadows and abstract shapes',
    'comedy': 'a goofy cartoon chibi anime character with stubby limbs, wide blank eyes or funny comical pose',
}

HERO_PROMPTS = [
    'an iconic medium or close-up shot of an anime fighter unleashing glowing power or aura',
    'a sharp dynamic anime combat frame with a clearly visible fighter lunging or slashing',
    'a dramatic close-up of an intense anime warrior surrounded by bright elemental sparks or energy',
]

WEAK_EDIT_PROMPTS = [
    'a tiny distant figure lost in a vast empty beach, desert or sky',
    'a close-up of disembodied feet, legs or a stationary hand',
    'a dark murky cluttered frame hard to make out on a small screen',
    'an empty indoor room, dark wooden floor, corridor or wall with almost no person visible',
    'a goofy cartoon chibi anime gag, stubby silhouette or comical funny reaction',
    'a motionless character lying on the ground or standing calmly looking at the camera',
]

PROMPT_SIG = hashlib.sha1(
    json.dumps([ACTION_PROMPTS, NON_ACTION_PROMPTS, BAN_PROMPTS, HERO_PROMPTS, WEAK_EDIT_PROMPTS], sort_keys=True).encode()
).hexdigest()[:12]

CACHE_PATH = os.path.join(HERE, 'work', 'action_cache.json')
_TEXT_EMB = None


def is_enabled() -> bool:
    return os.environ.get('ACTION_CHECK', '1').strip() != '0'


def card_max() -> float:
    return float(os.environ.get('CARD_MAX', -0.06))


def ban_margin() -> float:
    return float(os.environ.get('ACTION_BAN_MARGIN', 0.01))


def comedy_ban_margin() -> float:
    return float(os.environ.get('COMEDY_BAN_MARGIN', -0.035))


def _text_embeddings():
    global _TEXT_EMB
    if _TEXT_EMB is None:
        import charvis
        ta = charvis.embed_text(ACTION_PROMPTS)
        tn = charvis.embed_text(NON_ACTION_PROMPTS)
        ban_keys = list(BAN_PROMPTS.keys())
        tb = charvis.embed_text([BAN_PROMPTS[k] for k in ban_keys])
        th = charvis.embed_text(HERO_PROMPTS)
        tw = charvis.embed_text(WEAK_EDIT_PROMPTS)
        _TEXT_EMB = (ta, tn, ban_keys, tb, th, tw)
    return _TEXT_EMB


def _load_cache(cache_path: str = CACHE_PATH) -> dict:
    try:
        data = json.load(open(cache_path, encoding='utf-8'))
        if data.get('_sig') == PROMPT_SIG and isinstance(data.get('frames'), dict):
            return data
    except Exception:
        pass
    return {'_sig': PROMPT_SIG, 'frames': {}}


def _save_cache(cache: dict, cache_path: str = CACHE_PATH) -> None:
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        frames = cache.get('frames', {})
        if len(frames) > 12000:
            # Keep newest entries bounded so the file stays compact across retries.
            keys = list(frames.keys())[-8000:]
            cache['frames'] = {k: frames[k] for k in keys}
        json.dump(cache, open(cache_path, 'w', encoding='utf-8'))
    except Exception:
        pass


def _extract_frames(src: str, times: list[float], w: int = 448):
    """Extract PIL RGB frames at sorted timestamps using OpenCV with ffmpeg fallback."""
    from PIL import Image
    import charvis

    if not times or not (os.path.exists(src) or src.startswith(('http://', 'https://'))):
        return [None] * len(times)

    order = sorted(range(len(times)), key=lambda i: times[i])
    out = [None] * len(times)
    try:
        import cv2
        cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            cap = None
    except Exception:
        cap = None

    if cap is not None:
        import cv2
        fps = cap.get(cv2.CAP_PROP_FPS) or 23.976
        last_t, last_rgb = None, None
        for idx in order:
            t = max(0.0, float(times[idx]))
            ok, fr = False, None
            if last_t is not None and 0.0 <= t - last_t <= 2.5:
                steps = int(round((t - last_t) * fps))
                if steps == 0 and last_rgb is not None:
                    out[idx] = last_rgb
                    continue
                for _ in range(max(0, steps - 1)):
                    cap.grab()
                ok, fr = cap.read()
            else:
                cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
                ok, fr = cap.read()
            if ok and fr is not None:
                h0, w0 = fr.shape[:2]
                if w0 > w:
                    nh = max(2, int(round(h0 * w / w0)))
                    fr = cv2.resize(fr, (w, nh), interpolation=cv2.INTER_AREA)
                rgb = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
                out[idx] = rgb
                last_t, last_rgb = t, rgb
            else:
                last_t, last_rgb = None, None
        cap.release()

    for idx in range(len(times)):
        if out[idx] is None:
            try:
                out[idx] = charvis.frame(src, float(times[idx]), w=w)
            except Exception:
                out[idx] = None
    return out


def score_frames(src: str, times: list[float], cmax: float | None = None,
                 cache_path: str = CACHE_PATH, use_cache: bool = True) -> list[dict | None]:
    """Score arbitrary frame timestamps in `src` with CLIP action vs non-action prompts."""
    if not times:
        return []
    cmax = card_max() if cmax is None else float(cmax)
    bmarg = ban_margin()
    cmarg = comedy_ban_margin()
    cache = _load_cache(cache_path) if use_cache else {'_sig': PROMPT_SIG, 'frames': {}}
    frames_cache = cache['frames']
    ep_key = os.path.basename(src)

    results = [None] * len(times)
    missing = []
    for i, t in enumerate(times):
        ck = f'{ep_key}:{round(float(t), 2):.2f}'
        cached = frames_cache.get(ck)
        if cached is not None:
            # Re-evaluate card threshold dynamically in case CARD_MAX env changed.
            rec = dict(cached)
            rec['card'] = rec['act'] < cmax
            results[i] = rec
        else:
            missing.append((i, float(t), ck))

    if missing:
        import charvis
        ims = _extract_frames(src, [m[1] for m in missing])
        valid = [(m, im) for m, im in zip(missing, ims) if im is not None]
        if valid:
            ta, tn, ban_keys, tb, th, tw = _text_embeddings()
            E = charvis.embed_images([im for _, im in valid], batch=48)
            sa = (E @ ta.T).max(axis=1)
            sn = (E @ tn.T).max(axis=1)
            sh = (E @ th.T).max(axis=1)
            sw = (E @ tw.T).max(axis=1)
            sb_mat = E @ tb.T
            comedy_idx = ban_keys.index('comedy') if 'comedy' in ban_keys else -1
            room_idx = ban_keys.index('room') if 'room' in ban_keys else -1
            for row, ((idx, t_val, ck), _) in enumerate(valid):
                max_a = float(sa[row])
                max_n = float(sn[row])
                act = max_a - max_n
                hero = float(sh[row] - sw[row])
                b_idx = int(np.argmax(sb_mat[row]))
                max_ban = float(sb_mat[row, b_idx])
                ban_kind = ban_keys[b_idx] if (max_ban - max_a) >= bmarg else ''
                if not ban_kind and comedy_idx >= 0:
                    com_sim = float(sb_mat[row, comedy_idx])
                    if (com_sim - max_a) >= cmarg and com_sim >= float(sh[row]) - 0.03:
                        ban_kind = 'comedy'
                        max_ban = com_sim
                if not ban_kind and room_idx >= 0:
                    rm_sim = float(sb_mat[row, room_idx])
                    if (rm_sim - max_a) >= -0.015 and rm_sim >= float(sh[row]) - 0.015:
                        ban_kind = 'room'
                        max_ban = rm_sim
                rec = dict(
                    t=round(t_val, 3),
                    act=round(act, 5),
                    hero=round(hero, 5),
                    max_act=round(max_a, 5),
                    max_non=round(max_n, 5),
                    ban_score=round(max_ban - max_a, 5),
                    ban_kind=ban_kind,
                    card=bool(act < cmax),
                )
                results[idx] = rec
                frames_cache[ck] = {k: v for k, v in rec.items() if k != 'card'}
            if use_cache:
                _save_cache(cache, cache_path)
    return results


def shot_sample_times(s: float, e: float) -> list[float]:
    dur = max(0.0, float(e) - float(s))
    if dur >= 1.0:
        return [round(float(s) + p * dur, 3) for p in (0.15, 0.50, 0.82)]
    if dur >= 0.70:
        return [round(float(s) + 0.35 * dur, 3), round(float(s) + 0.70 * dur, 3)]
    return [round(float(s) + 0.50 * dur, 3)]


def score_shots(shots: list[dict], src_fn, cmax: float | None = None,
                cache_path: str = CACHE_PATH, log=print) -> list[dict]:
    """Attach `act`, `act_min`, `hero`, `hero_min`, `card`, `ban_drop`, `ban_kind`, `ban_score` to each shot."""
    if not shots:
        return shots
    cmax = card_max() if cmax is None else float(cmax)
    if not is_enabled():
        for s in shots:
            s.setdefault('act', 0.0)
            s.setdefault('act_min', 0.0)
            s.setdefault('hero', 0.0)
            s.setdefault('hero_min', 0.0)
            s.setdefault('card', False)
            s.setdefault('ban_drop', False)
            s.setdefault('ban_kind', '')
            s.setdefault('ban_score', -1.0)
        return shots

    by_ep = {}
    for idx, sh in enumerate(shots):
        by_ep.setdefault(sh['ep'], []).append((idx, sh))

    for ep, items in by_ep.items():
        src = src_fn(ep)
        flat_times = []
        spans = []
        for idx, sh in items:
            ts = shot_sample_times(sh['s'], sh['e'])
            spans.append((idx, sh, len(flat_times), len(flat_times) + len(ts)))
            flat_times.extend(ts)
        scored = score_frames(src, flat_times, cmax=cmax, cache_path=cache_path)
        for idx, sh, a, b in spans:
            vals = [r for r in scored[a:b] if r is not None]
            if not vals:
                sh['act'] = 0.0
                sh['act_min'] = 0.0
                sh['hero'] = 0.0
                sh['hero_min'] = 0.0
                sh['card'] = False
                sh['ban_drop'] = False
                sh['ban_kind'] = ''
                sh['ban_score'] = -1.0
                continue
            acts = [v['act'] for v in vals]
            heroes = [float(v.get('hero', 0.0)) for v in vals]
            sh['act'] = float(np.mean(acts))
            sh['act_min'] = float(min(acts))
            sh['hero'] = float(np.mean(heroes))
            sh['hero_min'] = float(min(heroes))
            sh['card'] = any(v['card'] for v in vals)
            bans = [v for v in vals if v.get('ban_kind')]
            # Ban post-drop when majority/all sampled frames read as non-hero/weak-composition,
            # any frame triggers while mean act < 0.06, OR severe framing defect ('distant'/'limb'/'scenery'/'aftermath'/'clutter')
            # appears while hero score is low (< 0.025).
            strong_ban = max(vals, key=lambda v: v['ban_score'])
            has_comedy = any(v.get('ban_kind') == 'comedy' for v in vals)
            hard_frame_ban = any(
                v.get('ban_kind') in ('distant', 'limb', 'scenery', 'room', 'aftermath', 'clutter')
                for v in vals
            )
            sh['ban_drop'] = bool(
                len(bans) == len(vals)
                or (bans and sh['act'] < 0.06)
                or (hard_frame_ban and sh['hero'] < 0.035)
                or (has_comedy and sh['hero'] < 0.06)
            )
            sh['ban_kind'] = strong_ban.get('ban_kind', '') if sh['ban_drop'] else ''
            sh['ban_score'] = float(strong_ban['ban_score'])

    if log:
        acts_all = np.array([s['act'] for s in shots], dtype=float)
        n_card = sum(1 for s in shots if s.get('card'))
        n_ban = sum(1 for s in shots if s.get('ban_drop'))
        pcts = np.percentile(acts_all, [0, 10, 25, 50, 70, 80, 90, 100])
        log(
            f'action_check: {len(shots)} shots | cards={n_card} (<{cmax:.2f}) | ban_drop={n_ban} | '
            f'act min={pcts[0]:+.3f} p10={pcts[1]:+.3f} p50={pcts[3]:+.3f} '
            f'p70={pcts[4]:+.3f} p80={pcts[5]:+.3f} p90={pcts[6]:+.3f} max={pcts[7]:+.3f}',
            flush=True,
        )
    return shots


def _scan_episode_shots(ep: str, src: str) -> list[dict]:
    """Lightweight shot scanner matching auto.py's cut logic for calibration."""
    raw = subprocess.run(
        ['ffmpeg', '-nostdin', '-v', 'error', '-i', src, '-vf',
         'fps=12,scale=64:36:flags=area,format=rgb24', '-f', 'rawvideo', '-'],
        capture_output=True, check=True,
    ).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, 36, 64, 3).astype(np.float32)
    gray = fr.mean(axis=3)
    diff = np.concatenate([[0], np.abs(np.diff(gray, axis=0)).mean(axis=(1, 2))])
    med = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(diff, 12, mode='edge'), 25), axis=1)[:len(diff)]
    cuts = [0] + [i for i in range(1, len(diff)) if diff[i] > max(18, 4 * med[i])] + [len(diff)]
    dur = len(diff) / 12.0
    lo, hi = 25.0, dur - 140.0
    shots = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        if b - a < 3:
            continue
        s, e = a / 12.0, b / 12.0
        if e - s < 0.45 or s < lo or e > hi:
            continue
        g = gray[a:b]
        if float(g.mean()) < 18 or float(g.std(axis=(1, 2)).mean()) < 12:
            continue
        shots.append(dict(ep=ep, s=round(s + 0.04, 3), e=round(e - 0.04, 3)))
    return shots


def calibrate(ep_codes: list[str]) -> None:
    """Download episodes if needed and dump act/card/window statistics for threshold calibration."""
    from drive_index import library
    eps, _ = library()
    src_fn = lambda code: os.path.join(HERE, 'src', code.replace(':', '__') + '.mp4')
    os.makedirs(os.path.join(HERE, 'src'), exist_ok=True)
    for ep in ep_codes:
        if ep not in eps:
            print(f'calibrate: {ep} not found in drive_index', flush=True)
            continue
        dst = src_fn(ep)
        if not (os.path.exists(dst) and os.path.getsize(dst) > 10_000_000):
            import drive_range
            if not drive_range.download_file(eps[ep].get('drive_id', ''), eps[ep].get('name', ''), dst):
                subprocess.run([sys.executable, '-m', 'gdown', eps[ep]['drive_id'], '-O', dst, '-q'], check=True)
        shots = _scan_episode_shots(ep, dst)
        print(f'\n=== CALIBRATE {ep} ({len(shots)} shots) ===', flush=True)
        score_shots(shots, src_fn, log=print)
        by_act = sorted(shots, key=lambda x: x['act'])
        print('Bottom 15 shots (cards/calm):', flush=True)
        for sh in by_act[:15]:
            print(f"  {sh['s']:7.1f}-{sh['e']:7.1f}s act={sh['act']:+.4f} min={sh['act_min']:+.4f} card={sh['card']} ban={sh.get('ban_kind') or '-'}", flush=True)
        print('Top 15 shots (action):', flush=True)
        for sh in by_act[-15:][::-1]:
            print(f"  {sh['s']:7.1f}-{sh['e']:7.1f}s act={sh['act']:+.4f} min={sh['act_min']:+.4f} ban={sh.get('ban_kind') or '-'}", flush=True)
        # 120s window scan (step 10s, >=12 non-card shots)
        non_card = [s for s in shots if not s['card']]
        p70 = float(np.percentile([s['act'] for s in non_card], 70)) if non_card else 0.0
        wins = []
        if non_card:
            s_min = int(min(s['s'] for s in non_card))
            s_max = int(max(s['e'] for s in non_card))
            for w0 in range(s_min, max(s_min + 1, s_max - 119), 10):
                ws = [s for s in non_card if s['s'] >= w0 and s['e'] <= w0 + 120]
                if len(ws) >= 12:
                    sa = sorted(s['act'] for s in ws)
                    bh = float(np.mean(sa[len(sa) // 2:]))
                    gt05 = sum(s['act'] > 0.05 for s in ws) / len(ws)
                    gtp70 = sum(s['act'] > p70 for s in ws) / len(ws)
                    wins.append((bh, w0, w0 + 120, len(ws), gt05, gtp70))
        wins.sort(reverse=True)
        print(f'Top 8 120s windows (non-card p70={p70:+.4f}):', flush=True)
        for bh, a, b, cnt, g05, g70 in wins[:8]:
            print(f'  {a:4d}-{b:4d}s: better_half={bh:+.4f} shots={cnt:2d} >0.05={g05:.0%} >p70={g70:.0%}', flush=True)
        # Focus windows from problem descriptions
        for label, wa, wb in [('S5E02 talk+flashes (900-1080)', 900, 1080),
                              ('S3E02 campfire+rules (880-1020)', 880, 1020),
                              ('S1E22 hashira meeting (150-300)', 150, 300)]:
            if (label.startswith('S5E02') and 'S5E02' in ep) or (label.startswith('S3E02') and 'S3E02' in ep) or (label.startswith('S1E22') and 'S1E22' in ep):
                sub = [s for s in shots if s['e'] >= wa and s['s'] <= wb]
                print(f'Focus {label} ({len(sub)} shots):', flush=True)
                for sh in sub[:35]:
                    print(f"  {sh['s']:7.1f}-{sh['e']:7.1f}s act={sh['act']:+.4f} min={sh['act_min']:+.4f} card={sh['card']} ban={sh.get('ban_kind') or '-'}({sh.get('ban_score',0):+.3f})", flush=True)


def _z(vals: list[float]) -> np.ndarray:
    arr = np.asarray(vals, dtype=float)
    if arr.size == 0:
        return arr
    return (arr - arr.mean()) / (arr.std() + 1e-6)


def expand_fight_scene(
    ep_shots: list[dict],
    ia: float,
    ib: float,
    ep_p70: float,
    min_need: int = 48,
    init_maxpad: int = 120,
    wide_maxpad: int = 210,
    act_min: float = 0.025,
    best_win_bounds: tuple[float, float] | None = None,
) -> tuple[list[dict], int, str]:
    """Expand an episode fight window cleanly without starving the impact pool.

    Prefers high-action non-banned shots within [ia - pad, ib + pad]. If that leaves too
    few shots for meaningful top-percent curation, bridges connected fight blocks in the
    same episode (gap <= 45s) and same-episode peak action shots before relaxing bans.
    """
    if not ep_shots:
        return [], 0, 'empty'

    cmax = card_max()
    thr = max(float(ep_p70), float(act_min))
    clean_fight = lambda s: (
        not s.get('ban_drop')
        and s.get('act', 0.0) >= thr
        and s.get('act_min', s.get('act', 0.0)) >= cmax
    )

    scene, final_pad = [], 0
    for pad in range(0, int(init_maxpad) + 1, 30):
        scene = [
            s for s in ep_shots
            if s['s'] >= ia - pad and s['e'] <= ib + pad and clean_fight(s)
        ]
        final_pad = pad
        if len(scene) >= min_need:
            return scene, final_pad, 'local-pad'

    for pad in range(final_pad + 30, int(wide_maxpad) + 1, 30):
        scene = [
            s for s in ep_shots
            if s['s'] >= ia - pad and s['e'] <= ib + pad and clean_fight(s)
        ]
        final_pad = pad
        if len(scene) >= min_need:
            return scene, final_pad, 'wide-pad'

    # Still thin: absorb contiguous fight blocks connected to the window or best_win.
    seen = {id(s) for s in scene}
    hot = sorted((s for s in ep_shots if clean_fight(s) and s.get('hero', 0.0) >= -0.025), key=lambda x: x['s'])
    blocks = []
    for s in hot:
        if blocks and s['s'] - blocks[-1][1] <= 45.0:
            blocks[-1][1] = max(blocks[-1][1], s['e'])
            blocks[-1][2].append(s)
        else:
            blocks.append([s['s'], s['e'], [s]])
    w_lo, w_hi = ia - final_pad, ib + final_pad
    bw_lo, bw_hi = best_win_bounds if best_win_bounds else (ia, ib)
    note = 'wide-pad'
    for ba, bb, bs in blocks:
        touches_talk = bb >= w_lo and ba <= w_hi
        touches_bw = bb >= bw_lo and ba <= bw_hi
        if touches_talk or touches_bw:
            for s in bs:
                if id(s) not in seen:
                    scene.append(s)
                    seen.add(id(s))
            note = 'bridged-fight'

    # If still under target, take remaining clean peak action shots from the same episode.
    target_floor = max(28, int(round(min_need * 0.75)))
    if len(scene) < target_floor:
        extra = [s for s in hot if id(s) not in seen]
        extra.sort(key=lambda s: (s.get('act', 0.0) + max(-0.05, s.get('hero', 0.0))), reverse=True)
        for s in extra:
            scene.append(s)
            seen.add(id(s))
            note = 'ep-clean-fight'
            if len(scene) >= min_need:
                break

    # Thin constrained safety: only relax bans inside window if clean shots < 18.
    if len(scene) < 18:
        soft = [
            s for s in ep_shots
            if id(s) not in seen
            and s['s'] >= ia - final_pad and s['e'] <= ib + final_pad
            and (s.get('act', 0.0) > ep_p70 or (ia <= s['s'] and s['e'] <= ib))
        ]
        soft.sort(key=lambda s: (not s.get('ban_drop'), -s.get('ban_score', 0.0), s.get('act', 0.0) + s.get('hero', 0.0)), reverse=True)
        for s in soft:
            scene.append(s)
            seen.add(id(s))
            note = 'soft-fallback'
            if len(scene) >= 24:
                break

    scene.sort(key=lambda s: s['s'])
    return scene, final_pad, note


def select_impact_pool(
    pool: list[dict],
    impact_pct: float = 85.0,
    constrained: bool = False,
    min_keep: int = 18,
    soft_ban_floor: int = 12,
) -> tuple[list[dict], float, str]:
    """Filter banned shots cleanly and enforce an actual top-fraction impact cut."""
    if not pool:
        return [], 0.0, 'empty'

    clean = [s for s in pool if not s.get('ban_drop')]
    if len(clean) >= soft_ban_floor:
        work = clean
        mode = 'clean'
    else:
        banned = sorted(
            (s for s in pool if s.get('ban_drop')),
            key=lambda s: (s.get('ban_score', 0.0), -(s.get('act', 0.0) + s.get('hero', 0.0))),
        )
        need = max(0, min(len(pool), soft_ban_floor) - len(clean))
        work = clean + banned[:need]
        mode = f'clean+{need}soft'

    if len(work) <= min_keep:
        lo = min((s.get('impact', 0.0) for s in work), default=0.0)
        return work, float(lo), mode

    eff_min_keep = max(min_keep, 22) if len(work) >= 48 else min_keep
    pct = min(float(impact_pct), 60.0 if len(work) >= 48 else 50.0) if constrained else float(impact_pct)
    gate = float(np.percentile([s.get('impact', 0.0) for s in work], pct))
    gated = [s for s in work if s.get('impact', 0.0) >= gate]
    if len(gated) >= eff_min_keep:
        return gated, gate, f'{mode}-p{pct:.0f}'

    # Percentile yielded fewer than eff_min_keep: take top max(eff_min_keep, 60%) cleanly.
    keep_n = max(eff_min_keep, int(round(len(work) * 0.60)))
    keep_n = min(keep_n, len(work))
    ranked = sorted(work, key=lambda s: s.get('impact', 0.0), reverse=True)
    kept = ranked[:keep_n]
    eff_gate = float(kept[-1].get('impact', 0.0)) if kept else gate
    return kept, eff_gate, f'{mode}-top{keep_n}'


def rank_finisher_candidates(candidates: list[dict], card_max_val: float | None = None, min_len: float = 0.0) -> list[dict]:
    """Return finisher candidates ranked best-first, preferring hero combat framing & sufficient duration."""
    if not candidates:
        return []
    cmax = card_max() if card_max_val is None else float(card_max_val)

    non_ban = [s for s in candidates if not s.get('ban_drop')]
    pool = non_ban or list(candidates)

    if min_len > 0.0:
        long_enough = [s for s in pool if (s.get('e', 0.0) - s.get('s', 0.0)) >= min_len]
        if long_enough:
            pool = long_enough

    consistent = [s for s in pool if s.get('act_min', s.get('act', 0.0)) >= cmax]
    if consistent:
        pool = consistent

    if len(pool) >= 4:
        hero_cut = min(0.0, float(np.percentile([s.get('hero', 0.0) for s in pool], 35)))
        hero_cands = [s for s in pool if s.get('hero', 0.0) >= hero_cut]
        if hero_cands:
            pool = hero_cands

        mot_cut = float(np.percentile([s.get('motion', 0.0) for s in pool], 25))
        kin = [s for s in pool if s.get('motion', 0.0) >= mot_cut]
        if kin:
            pool = kin

    if len(pool) == 1:
        return pool

    hz = _z([s.get('hero', 0.0) for s in pool])
    az = _z([s.get('act', 0.0) for s in pool])
    amz = _z([s.get('act_min', s.get('act', 0.0)) for s in pool])
    sz = _z([s.get('sat', 0.0) for s in pool])
    iz = _z([s.get('impact', 0.0) for s in pool])
    scores = 1.25 * hz + 0.90 * az + 0.30 * amz + 0.25 * sz + 0.40 * iz
    order = np.argsort(-scores, kind='stable')
    return [pool[int(i)] for i in order]


def select_finisher(candidates: list[dict], card_max_val: float | None = None) -> dict | None:
    """Choose the climax final shot prioritizing visual hero framing + dynamic combat over pan noise."""
    ranked = rank_finisher_candidates(candidates, card_max_val=card_max_val)
    return ranked[0] if ranked else None


def ordered_slice_offsets(s_start: float, s_end: float, dur: float, pk_t: float | None = None, step: float = 0.25) -> list[float]:
    """Return candidate slice starts within [s_start, s_end - dur], ordered closest to peak action pk_t."""
    if s_end - s_start < dur - 1e-6:
        return []
    pk = (s_start + s_end) / 2.0 if pk_t is None else float(pk_t)
    lead = min(0.08, dur * 0.3)
    target_st = min(max(pk - lead, s_start), s_end - dur)
    starts = []
    t = float(s_start)
    while t + dur <= s_end + 1e-6:
        starts.append(round(t, 3))
        t += step
    starts.sort(key=lambda x: abs(x - target_st))
    return starts


if __name__ == '__main__':
    if '--calibrate' in sys.argv:
        eps_arg = [a for a in sys.argv[1:] if a != '--calibrate']
        calibrate(eps_arg or ['demon-slayer-kimetsu-no-yaiba:S5E02', 'jujutsu-kaisen:S3E02'])
