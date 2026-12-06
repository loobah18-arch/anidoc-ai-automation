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
    'a sword slash',
    'a glowing energy attack',
    'an explosion with debris',
    'a high-speed punch',
    'a magic technique with fire, water or lightning',
    'a character leaping to attack',
    'a character bleeding in battle',
]

NON_ACTION_PROMPTS = [
    'two characters calmly talking',
    'a character standing still',
    'a landscape with no people',
    'a close-up of a character eating or smiling',
    'a dark blank frame or title card',
    'a screen of japanese text',
    'vertical japanese writing over a blue sky',
    'a big japanese title logo on a yellow background',
    'an episode title card',
    'staff credits text over a dark background',
    'an empty building interior or staircase',
    'a character sitting by a campfire',
    'a group standing and listening',
    'a close-up of a hand',
    'a person seen from behind on a sofa',
    'a plain bright yellow screen',
]

# Post-drop visual bans (scored from the same image embeddings at negligible cost).
BAN_PROMPTS = {
    'hand': 'a close-up of a hand',
    'back': 'a character seen from behind or the back of a head',
    'scenery': 'an empty landscape or scenery with no people',
    'crying': 'a close-up of a character crying with tears',
}

PROMPT_SIG = hashlib.sha1(
    json.dumps([ACTION_PROMPTS, NON_ACTION_PROMPTS, BAN_PROMPTS], sort_keys=True).encode()
).hexdigest()[:12]

CACHE_PATH = os.path.join(HERE, 'work', 'action_cache.json')
_TEXT_EMB = None


def is_enabled() -> bool:
    return os.environ.get('ACTION_CHECK', '1').strip() != '0'


def card_max() -> float:
    return float(os.environ.get('CARD_MAX', -0.06))


def ban_margin() -> float:
    return float(os.environ.get('ACTION_BAN_MARGIN', 0.01))


def _text_embeddings():
    global _TEXT_EMB
    if _TEXT_EMB is None:
        import charvis
        ta = charvis.embed_text(ACTION_PROMPTS)
        tn = charvis.embed_text(NON_ACTION_PROMPTS)
        ban_keys = list(BAN_PROMPTS.keys())
        tb = charvis.embed_text([BAN_PROMPTS[k] for k in ban_keys])
        _TEXT_EMB = (ta, tn, ban_keys, tb)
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

    if not times or not os.path.exists(src):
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
            ta, tn, ban_keys, tb = _text_embeddings()
            E = charvis.embed_images([im for _, im in valid], batch=48)
            sa = (E @ ta.T).max(axis=1)
            sn = (E @ tn.T).max(axis=1)
            sb_mat = E @ tb.T
            for row, ((idx, t_val, ck), _) in enumerate(valid):
                max_a = float(sa[row])
                max_n = float(sn[row])
                act = max_a - max_n
                b_idx = int(np.argmax(sb_mat[row]))
                max_ban = float(sb_mat[row, b_idx])
                ban_kind = ban_keys[b_idx] if (max_ban - max_a) >= bmarg else ''
                rec = dict(
                    t=round(t_val, 3),
                    act=round(act, 5),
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
    if dur >= 0.75:
        return [round(float(s) + 0.35 * dur, 3), round(float(s) + 0.70 * dur, 3)]
    return [round(float(s) + 0.50 * dur, 3)]


def score_shots(shots: list[dict], src_fn, cmax: float | None = None,
                cache_path: str = CACHE_PATH, log=print) -> list[dict]:
    """Attach `act`, `act_min`, `card`, `ban_drop`, `ban_kind` to each shot dict."""
    if not shots:
        return shots
    cmax = card_max() if cmax is None else float(cmax)
    if not is_enabled():
        for s in shots:
            s.setdefault('act', 0.0)
            s.setdefault('act_min', 0.0)
            s.setdefault('card', False)
            s.setdefault('ban_drop', False)
            s.setdefault('ban_kind', '')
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
                sh['card'] = False
                sh['ban_drop'] = False
                sh['ban_kind'] = ''
                continue
            acts = [v['act'] for v in vals]
            sh['act'] = float(np.mean(acts))
            sh['act_min'] = float(min(acts))
            sh['card'] = any(v['card'] for v in vals)
            bans = [v for v in vals if v.get('ban_kind')]
            # Ban post-drop when majority/all sampled frames read as hand/back/scenery/crying
            # OR any frame strongly reads as one while mean act is not clearly high combat.
            strong_ban = max(vals, key=lambda v: v['ban_score'])
            sh['ban_drop'] = bool(
                len(bans) == len(vals)
                or (bans and sh['act'] < 0.06)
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


if __name__ == '__main__':
    if '--calibrate' in sys.argv:
        eps_arg = [a for a in sys.argv[1:] if a != '--calibrate']
        calibrate(eps_arg or ['demon-slayer-kimetsu-no-yaiba:S5E02', 'jujutsu-kaisen:S3E02'])
