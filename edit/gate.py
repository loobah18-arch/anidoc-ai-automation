"""Quality gate, run after the Short is rendered and before the YouTube upload.

Checks
  character  : the topic character is on screen in most cuts of the edit (charvis image refs)    GATE_CHAR_MIN (0.5)
  loudness   : the narrator voice and the finished Short are inside their loudness targets (ffmpeg ebur128)
  captions   : every caption row stays inside the safe frame (ASS \\pos + rendered text width + margins)
  video      : the file exists and is a valid Short length
A check that cannot run (missing tool, no refs ...) is reported as "skipped" and does not fail the gate, so the
pipeline falls back to its old behaviour. Writes out/gate.json and `gate=pass|fail` to $GITHUB_OUTPUT. Always exits 0.
"""
import json, os, re, subprocess, sys, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE); sys.path.insert(0, HERE)
import meta_utils as mu
OUT = os.path.abspath('../out')
CHAR_MIN = float(os.environ.get('GATE_CHAR_MIN', 0.5))
VOICE_I = (float(os.environ.get('GATE_VOICE_I_MIN', -15)), float(os.environ.get('GATE_VOICE_I_MAX', -9)))
SHORT_I = (float(os.environ.get('GATE_I_MIN', -18)), float(os.environ.get('GATE_I_MAX', -4)))
NARR_I = (float(os.environ.get('GATE_NARR_I_MIN', -17)), float(os.environ.get('GATE_NARR_I_MAX', -8)))
TP_MAX = float(os.environ.get('GATE_TP_MAX', -1.0))      # hard rule: true peak <= -1.0 dBTP
FIGHT_ACT_MIN = float(os.environ.get('GATE_ACT_MIN', 0.025))
FIGHT_SHARE_MIN = float(os.environ.get('GATE_FIGHT_SHARE', 0.70))
HOLD_MAX_S = float(os.environ.get('GATE_HOLD_MAX', 2.0))
SAFE_X = float(os.environ.get('GATE_SAFE_X', 0.04))        # fraction of the width kept clear at each side
SAFE_Y = (float(os.environ.get('GATE_SAFE_TOP', 0.12)), float(os.environ.get('GATE_SAFE_BOTTOM', 0.80)))   # Shorts UI covers the rest
checks, reasons = {}, []
_SAFE_SET = 'GATE_SAFE_TOP' in os.environ or 'GATE_SAFE_BOTTOM' in os.environ


def jload(p, default=None):
    try:
        return json.load(open(p))
    except Exception:
        return default


def ebur(path, ss=None, t=None):
    cmd = ['ffmpeg', '-nostdin', '-hide_banner']
    if ss is not None:
        cmd += ['-ss', f'{ss:.3f}']
    if t is not None:
        cmd += ['-t', f'{t:.3f}']
    cmd += ['-i', path, '-vn', '-af', 'ebur128=peak=true', '-f', 'null', '-']
    err = subprocess.run(cmd, capture_output=True, text=True).stderr
    summ = err[err.rfind('Summary:'):]
    I = float(re.search(r'I:\s+(-?[\d.]+|-inf) LUFS', summ).group(1))
    tp = re.search(r'Peak:\s+(-?[\d.]+|-inf) dBFS', summ)
    return I, (float(tp.group(1)) if tp else None)


def duration(p):
    return float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', p],
                                capture_output=True, text=True).stdout)


def run(name, fn):
    try:
        r = fn()
    except Exception as ex:
        traceback.print_exc()
        r = dict(status='skipped', why=f'{type(ex).__name__}: {ex}'[:300])
    checks[name] = r
    if r.get('status') == 'fail':
        reasons.append(f"{name}: {r.get('why', '')}")
    print(f'gate {name}: {json.dumps(r)}', flush=True)


meta = jload(os.path.join(OUT, 'meta.json'), {})
convo = jload('work/convo/convo.json', {})
plan = jload('work/edit_plan.json', {})
video = meta.get('file') or ''


def c_video():
    if not video or not os.path.exists(video):
        return dict(status='fail', why='no rendered video')
    d = duration(video)
    ok = 10 <= d <= 61
    return dict(status='pass' if ok else 'fail', duration=round(d, 2), why='' if ok else f'duration {d:.1f}s outside 10-61s')


def c_character():
    lock = os.environ.get('CHAR_LOCK', '') == '1'       # strict character focus: verify or fail, never skip
    char_min = float(os.environ.get('GATE_CHAR_MIN_STRICT', 0.8)) if lock else CHAR_MIN
    on_screen = list(convo.get('on_screen') or meta.get('on_screen') or [])
    edit_char = (plan.get('character') or '').strip()
    topic = edit_char or (on_screen[0] if on_screen else None) or convo.get('title_name') or convo.get('character_name') or convo.get('topic_name') or meta.get('character_name')
    if not topic or (convo.get('topic_guess') and not edit_char):
        return dict(status='fail' if lock else 'skipped',
                    why='CHAR_LOCK: no topic character to verify' if lock else 'no topic character')
    import charvis
    series = (convo.get('ep') or meta.get('ep') or '').split(':')[0]
    cv = charvis.get(topic, series)
    if cv is None or not cv.image_mode:
        return dict(status='fail' if lock else 'skipped',
                    why='CHAR_LOCK: character refs unavailable; cannot verify' if lock else 'character refs unavailable')
    import drive_range as _dr
    _eps = {}

    def SRC(code):
        if _dr.enabled():
            if not _eps:
                from drive_index import library as _lib
                _eps.update(_lib()[0])
            u = _dr.source_url(code, _eps)
            if u:
                return u
        return 'src/' + code.replace(':', '__') + '.mp4'

    def _src_ok(code):
        s = SRC(code)
        return s.startswith('http') or os.path.exists(s)

    items = []; n_cuts = 0
    tempo = float(plan.get('tempo') or 120); P = 60.0 / tempo
    for c in plan.get('plan', []):
        if not _src_ok(c['ep']):
            continue
        d = (c['beats'][1] - c['beats'][0]) * P * c.get('speed', 1.0)
        if lock:                                        # 3 frames per cut: topic must verify across the shot
            items += [(SRC(c['ep']), c['start'] + d * f_) for f_ in (0.15, 0.5, 0.85)]
            n_cuts += 1
        else:
            items.append((SRC(c['ep']), c['start'] + d / 2))
            n_cuts += 1
    nar_items = []
    if convo.get('ep') and _src_ok(convo['ep']):
        s0, s1 = float(convo['s']), float(convo['e'])
        nar_items = [(SRC(convo['ep']), s0 + (s1 - s0) * f) for f in (0.15, 0.4, 0.65, 0.9)]
    if edit_char:
        if n_cuts < 4:
            return dict(status='fail', why='edit plan / source episodes missing for character check')
        if lock:
            _m = float(os.environ.get('GATE_CHAR_REL_MIN_STRICT', 0.04))
            cuts_b = cv.present_grouped(items, margin=_m)
            narr = [p for p in cv.present(nar_items, margin=_m) if p is not None]
            share = sum(cuts_b) / max(1, len(cuts_b))
            ok = share >= char_min
            return dict(status='pass' if ok else 'fail', character=edit_char, strict=True, cuts=len(cuts_b),
                        on_screen=int(sum(cuts_b)), share=round(share, 3),
                        narration_on_screen=f'{sum(narr)}/{len(narr)}',
                        why='' if ok else f'CHAR_LOCK: {edit_char} verified in {share:.0%} of cuts (< {char_min:.0%})')
        pres = cv.present(items + nar_items, margin=float(os.environ.get('GATE_CHAR_REL_MIN', 0.01)))
        cuts = [p for p in pres[:len(items)] if p is not None]
        narr = [p for p in pres[len(items):] if p is not None]
        share = sum(cuts) / max(1, len(cuts))
        ok = share >= CHAR_MIN
        return dict(status='pass' if ok else 'fail', character=edit_char, cuts=len(cuts), on_screen=int(sum(cuts)),
                    share=round(share, 3), narration_on_screen=f'{sum(narr)}/{len(narr)}',
                    why='' if ok else f'{edit_char} on screen in {share:.0%} of cuts (< {CHAR_MIN:.0%})')
    # SAME_FIGHT mode (opponent cuts inside the same fight are expected; verify talk matches on_screen/topic)
    if not nar_items:
        return dict(status='fail', why='talk source video missing for character check')
    pres_n = [p for p in cv.present(nar_items, margin=float(os.environ.get('GATE_CHAR_REL_MIN_STRICT', 0.04)) if lock else float(os.environ.get('CHAR_REL_MIN', -0.02))) if p is not None]
    talk_txt = (convo.get('talk_text') or '').lower()
    voc_ok = any(w.lower() in talk_txt for ch_ in (on_screen or [topic]) for w in ch_.split() if len(w) >= 3)
    ok = (sum(pres_n) >= 2) if lock else ((bool(pres_n) and any(pres_n)) or voc_ok)
    return dict(status='pass' if ok else 'fail', character=topic, same_fight=True,
                narration_on_screen=f'{sum(pres_n)}/{len(pres_n)}', vocative_present=voc_ok,
                why='' if ok else f'{topic} absent from talk frames and dialogue')


def c_loudness():
    out = dict()
    bad = []
    if os.path.exists('work/convo/narr.wav'):
        vi, vtp = ebur('work/convo/narr.wav')
        out.update(voice_I=vi, voice_TP=vtp)
        if not VOICE_I[0] <= vi <= VOICE_I[1]:
            bad.append(f'narrator voice {vi} LUFS outside {VOICE_I}')
    if video and os.path.exists(video):
        si, stp = ebur(video)
        out.update(short_I=si, short_TP=stp)
        if not SHORT_I[0] <= si <= SHORT_I[1]:
            bad.append(f'Short {si} LUFS outside {SHORT_I}')
        if stp is not None and stp > TP_MAX:
            bad.append(f'Short true peak {stp} dBFS > {TP_MAX}')
        cl = float(convo.get('conv_len') or 0)
        if cl > 3:
            ni, _ = ebur(video, 0, cl)
            out.update(narration_section_I=ni)
            if not NARR_I[0] <= ni <= NARR_I[1]:
                bad.append(f'narrated section {ni} LUFS outside {NARR_I}')
    if not out:
        return dict(status='skipped', why='no audio to measure')
    out.update(status='fail' if bad else 'pass', why='; '.join(bad))
    return out


def _parse_ass_ts(t_s):
    h, m, s = t_s.strip().split(':')
    return int(h) * 3600.0 + int(m) * 60.0 + float(s)


def c_captions(path='work/convo/captions.ass', lines_meta=None):
    if not os.path.exists(path):
        return dict(status='skipped', why='no captions')
    with open(path, encoding='utf-8') as f:
        txt = f.read()
    W = int(re.search(r'PlayResX:\s*(\d+)', txt).group(1)); H = int(re.search(r'PlayResY:\s*(\d+)', txt).group(1))
    safe_y = SAFE_Y if (_SAFE_SET or H / W > 1.5) else (0.05, 0.90)   # a 1080x1300 Short sits mid-screen, clear of most Shorts UI
    st = re.search(r'^Style:\s*Cap,([^,]+),(\d+(?:\.\d+)?),(?:[^,]*,){10}(-?\d+(?:\.\d+)?),', txt, re.M)
    font_name, size, spacing = st.group(1), float(st.group(2)), float(st.group(3))
    try:
        from PIL import ImageFont
        fp = subprocess.run(['fc-match', '-f', '%{file}', font_name], capture_output=True, text=True).stdout.strip()
        font = ImageFont.truetype(fp, int(size))
        width = lambda s: font.getlength(s) + spacing * max(0, len(s) - 1)
        how = os.path.basename(fp)
    except Exception:
        width = lambda s: len(s) * (0.66 * size + spacing)
        how = 'estimate'
    worst, bad, n = 0.0, [], 0
    events_1 = []
    for line in txt.splitlines():
        if not line.startswith('Dialogue: 1,'):
            continue                                                  # layer 1 = the visible text (layer 0 is the soft glow)
        fields = line.split(',', 9)
        t0_ev, t1_ev = _parse_ass_ts(fields[1]), _parse_ass_ts(fields[2])
        body = fields[9]
        pos = re.search(r'\\pos\((-?[\d.]+),(-?[\d.]+)\)', body)
        x, y = (float(pos.group(1)), float(pos.group(2))) if pos else (W / 2, H / 2)
        sc = [float(v) for v in re.findall(r'\\fscx(\d+(?:\.\d+)?)', body)] or [100.0]
        scale = sc[-1] / 100.0                                        # the settled size (the 106% pop lasts 90 ms)
        fs = [float(v) for v in re.findall(r'\\fs(\d+(?:\.\d+)?)', body)]
        if fs:
            scale *= fs[-1] / size
        bord = float((re.findall(r'\\bord(\d+(?:\.\d+)?)', body) or [0])[-1])
        rows = [re.sub(r'\{[^}]*\}', '', r) for r in body.split('\\N')]
        w = max(width(r) for r in rows) * scale + 2 * bord
        h = len(rows) * size * 1.15 * scale
        left, right, top, bottom = x - w / 2, x + w / 2, y - h / 2, y + h / 2
        n += 1
        events_1.append((t0_ev, t1_ev, ' / '.join(rows)))
        over = max(SAFE_X * W - left, right - (1 - SAFE_X) * W, safe_y[0] * H - top, bottom - safe_y[1] * H)
        if over > worst:
            worst = over
        if over > 0:
            bad.append(' / '.join(rows))
    if not n:
        return dict(status='skipped', why='no caption events')
    bad = list(dict.fromkeys(bad))
    if bad:
        return dict(status='fail', events=n, measured_with=how, worst_overflow_px=round(max(0, worst), 1),
                    why=f'{len(bad)} caption rows leave the safe frame, e.g. "{bad[0]}"')
    if os.environ.get('GATE_CAP_OVERLAP', '1') != '0':
        events_1.sort(key=lambda e: (e[0], e[1]))
        overlaps = [(e1, e2) for e1, e2 in zip(events_1, events_1[1:]) if e2[0] < e1[1] - 0.02]
        if overlaps:
            a_, b_ = overlaps[0]
            return dict(status='fail', events=n, measured_with=how, overlaps=len(overlaps),
                        why=f'{len(overlaps)} simultaneous caption events overlap ({a_[0]:.2f}-{a_[1]:.2f}s vs {b_[0]:.2f}-{b_[1]:.2f}s)')
    _lines = lines_meta if lines_meta is not None else (convo.get('lines') if os.path.abspath(path) == os.path.abspath('work/convo/captions.ass') else None)
    if _lines and os.environ.get('GATE_CAP_FACE', '1') != '0':
        safe_top_px = max(safe_y[0] * H, float(convo.get('question_bottom') or 0.0) + 8.0)
        safe_bot_px = safe_y[1] * H
        face_hits = []
        for lm in _lines:
            fb = lm.get('face_box')
            if not fb or len(fb) < 4:
                continue
            _, fy, _, fh = [float(v) for v in fb]
            cy = float(lm.get('y') or H * 0.72)
            ch = float(lm.get('h') or (size * 1.15))
            cap_top, cap_bot = cy - ch / 2, cy + ch / 2
            f_top, f_bot = fy, fy + fh
            if min(cap_bot, f_bot) - max(cap_top, f_top) > 4.0:
                can_below = (f_bot + 16.0 + ch) <= safe_bot_px
                can_above = (f_top - 16.0 - ch) >= safe_top_px
                if can_below or can_above:
                    face_hits.append(lm.get('t', ''))
        if face_hits:
            return dict(status='fail', events=n, measured_with=how, face_overlaps=len(face_hits),
                        why=f'{len(face_hits)} caption lines overlap an anime face when clear space existed, e.g. "{face_hits[0][:40]}"')
    return dict(status='pass', events=n, measured_with=how, worst_overflow_px=round(max(0, worst), 1), why='')


def _shown():
    P = 60.0 / float(plan.get('tempo') or 120)
    out = []
    for k, x in enumerate(plan.get('plan') or []):
        d = (x['beats'][1] - x['beats'][0]) * P * float(x.get('speed') or 1)
        out.append((k, x['ep'], float(x['start']), float(x['start']) + d))
    if convo.get('ep') and convo.get('s') is not None:
        out.append(('narration', convo['ep'], float(convo['s']), float(convo['e'])))
    return out


def c_repeats():
    sh_ = _shown()
    if not sh_:
        return dict(status='skipped', why='no edit plan')
    bad = [(a[0], b[0]) for i, a in enumerate(sh_) for b in sh_[i + 1:]
           if a[1] == b[1] and min(a[3], b[3]) - max(a[2], b[2]) > 0.2]
    return dict(status='fail' if bad else 'pass', cuts=len(sh_), repeats=len(bad),
                why='' if not bad else f'{len(bad)} cuts show footage already used, e.g. cuts {bad[0]}')


def c_credits(credit_zones=None, shown=None):
    sh_ = shown if shown is not None else _shown()
    if not sh_:
        return dict(status='skipped', why='no edit plan')
    if credit_zones is not None:
        zs = credit_zones
    else:
        zs = jload('work/credit_zones.json', None)
        if zs is None:
            hist_op = (jload('history.json', {}) or {}).get('openings2') or {}
            eps_needed = {ep for _, ep, _, _ in sh_}
            if any(ep in hist_op for ep in eps_needed):
                zs = {ep: hist_op.get(ep) or [] for ep in eps_needed}
    if zs is None:
        return dict(status='skipped', why='no credit zone scan')
    bad = [k for k, ep, a, b in sh_ if any(a < z1 and b > z0 for z0, z1 in (zs.get(ep) or []))]
    return dict(status='fail' if bad else 'pass', zones=sum(len(v) for v in zs.values() if isinstance(v, list)),
                why='' if not bad else f'{len(bad)} cuts come from an opening/ending/recap, e.g. {bad[0]}')


def c_fight(plan_data=None):
    p = plan_data if plan_data is not None else plan
    cuts = p.get('plan') or []
    if not cuts:
        return dict(status='fail', why='no cuts in edit plan')
    cards = [i for i, c in enumerate(cuts) if c.get('card')]
    if cards:
        return dict(status='fail', cuts=len(cuts), cards=len(cards),
                    why=f'{len(cards)} card/text/logo shots in edit plan, e.g. cut {cards[0]}')
    scored = [c for c in cuts if c.get('act') is not None]
    if not scored:
        return dict(status='skipped', why='no action_check scores in edit plan')
    act_min = float(os.environ.get('GATE_ACT_MIN', FIGHT_ACT_MIN))
    share_min = float(os.environ.get('GATE_FIGHT_SHARE', FIGHT_SHARE_MIN))
    ok_cnt = sum(float(c['act']) >= act_min for c in scored)
    share = ok_cnt / len(scored)
    ok = share >= share_min
    return dict(
        status='pass' if ok else 'fail', cuts=len(scored), fight_cuts=ok_cnt,
        fight_share=round(share, 3), act_min=act_min, cards=0,
        why='' if ok else f'only {share:.0%} of cuts meet act >= {act_min:.3f} (< {share_min:.0%})',
    )


def c_holds(plan_data=None):
    p = plan_data if plan_data is not None else plan
    cuts = p.get('plan') or []
    if len(cuts) <= 1:
        return dict(status='pass', pre_final_holds=0, max_pre_final_dur=0.0, why='')
    hold_max = float(os.environ.get('GATE_HOLD_MAX', HOLD_MAX_S))
    tempo = float(p.get('tempo') or 120.0); P = 60.0 / tempo
    too_long = []
    weak_holds = []
    max_d = 0.0
    n_holds = 0
    for i, c in enumerate(cuts[:-1]):
        beats = (c.get('beats') or [0, 1])
        d = float(c['dur']) if c.get('dur') is not None else (beats[1] - beats[0]) * P
        max_d = max(max_d, d)
        if d > hold_max + 0.01:
            too_long.append((i, round(d, 2)))
        if (beats[1] - beats[0]) >= 2:
            n_holds += 1
            if c.get('ban_drop') or (c.get('ep_act_p80') is not None and c.get('act') is not None and float(c['act']) < float(c['ep_act_p80']) - 1e-4):
                weak_holds.append((i, round(float(c.get('act') or 0.0), 4), round(float(c.get('ep_act_p80') or 0.0), 4)))
    if too_long:
        return dict(status='fail', pre_final_holds=n_holds, max_pre_final_dur=round(max_d, 2),
                    why=f'pre-final cut {too_long[0][0]} runs {too_long[0][1]:.2f}s (> {hold_max:.2f}s)')
    if weak_holds:
        return dict(status='fail', pre_final_holds=n_holds, max_pre_final_dur=round(max_d, 2),
                    why=f'non-top-20% shot held >=2 beats at cut {weak_holds[0][0]} (act={weak_holds[0][1]} < p80={weak_holds[0][2]})')
    return dict(status='pass', pre_final_holds=n_holds, max_pre_final_dur=round(max_d, 2), why='')


def c_names(meta_data=None, convo_data=None, lore_series=None, rc_chars=None):
    m = meta_data if meta_data is not None else meta
    cv = convo_data if convo_data is not None else convo
    series_k = (cv.get('ep') or m.get('ep') or '').split(':')[0]
    if lore_series is None:
        lore_all = jload('lore.json', {}) or {}
        lore_series = lore_all.get(series_k, {})
    if rc_chars is None:
        rc_chars = (jload('research_cache.json', {}) or {}).get(series_k, {}).get('characters', {})
    present = list(m.get('on_screen') or cv.get('on_screen') or [])
    if not present and cv.get('title_name') and not cv.get('topic_guess'):
        present = [cv['title_name']]
    known = mu.canonical_known_names(lore_series, {n: [n] for n in (rc_chars or {})}, {n: 1 for n in present})
    title_raw = re.sub(r'#\w+', '', m.get('title') or '').strip()
    bad_t = mu.off_screen_name(title_raw, present, known) if title_raw else None
    if bad_t:
        return dict(status='fail', why=f'title names off-screen character {bad_t}: {m.get("title")}')
    q = (cv.get('question') or m.get('question') or '').strip()
    if q:
        ok_q, why_q = mu.validate_question(q, present, known)
        if not ok_q:
            return dict(status='fail', why=f'question invalid ({why_q}): {q}')
    tags = [str(t) for t in (m.get('tags') or [])]
    allowed_tags = {'anime', 'animeedit', 'phonk', 'amv', 'shorts', 'demonslayer', 'demonslayerkimetsunoyaiba', 'jujutsukaisen', 'jjk'}
    if series_k:
        allowed_tags.add(re.sub(r'\W+', '', series_k.lower()))
    for nm in present:
        sh_n = ((lore_series or {}).get(nm) or {}).get('short') or ''
        for tok in [nm, sh_n] + list(known.get(nm) or []) + nm.split():
            cl = re.sub(r'\W+', '', str(tok).lower())
            if cl:
                allowed_tags.add(cl)
    for t in tags:
        tl = re.sub(r'\W+', '', t.lower())
        if not tl or tl in allowed_tags:
            continue
        for nm, als in known.items():
            if nm in present:
                continue
            for a_ in [nm] + list(als) + nm.split():
                al = re.sub(r'\W+', '', str(a_).lower())
                if len(al) >= 4 and tl == al:
                    return dict(status='fail', why=f'tag "{t}" names off-screen character {nm}')
    return dict(status='pass', on_screen=present, why='')


def c_meta(meta_data=None):
    m = meta_data if meta_data is not None else meta
    desc = (m.get('description') or '').strip()
    if not desc:
        return dict(status='fail', why='missing description')
    parts = desc.split('\n\n')
    body = parts[0].strip() if len(parts) > 1 else re.sub(r'(?:\s*#\w+)+\s*$', '', desc).strip()
    if not body:
        return dict(status='fail', why='description body empty before hashtags')
    if '\n' in body:
        return dict(status='fail', why='description body contains line breaks')
    if len(body) > 220:
        return dict(status='fail', length=len(body), why=f'description body {len(body)} chars > 220')
    if body[-1] not in '.!?':
        return dict(status='fail', length=len(body), why='description body does not end a complete sentence')
    return dict(status='pass', length=len(body), why='')


def main():
    run('video', c_video)
    run('repeats', c_repeats)
    run('credits', c_credits)
    if os.environ.get('GATE_FIGHT', '1') != '0':
        run('fight', c_fight)
    if os.environ.get('GATE_HOLDS', '1') != '0':
        run('holds', c_holds)
    run('captions', c_captions)
    if os.environ.get('GATE_NAMES', '1') != '0':
        run('names', c_names)
    if os.environ.get('GATE_META', '1') != '0':
        run('meta', c_meta)
    run('loudness', c_loudness)
    if os.environ.get('GATE_CHARACTER', '1') != '0':
        run('character', c_character)
    ok = not reasons
    res = dict(result='pass' if ok else 'fail', reasons=reasons, checks=checks, writer=meta.get('writer') or convo.get('writer'),
               character=meta.get('character_name'), song=meta.get('song'))
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(os.path.join(OUT, 'gate.json'), 'w'), indent=1)
    print('GATE', res['result'].upper(), '|', '; '.join(reasons) or 'all checks passed or skipped', flush=True)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
            f.write(f"gate={res['result']}\n")
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f:
            f.write(f"### Quality gate: {res['result'].upper()}\nwriter: {res['writer']} | character: {res['character']} | song: {res['song']}\n\n")
            for k, v in checks.items():
                f.write(f"- **{k}**: {v.get('status')} {v.get('why', '')}\n")
    return res


if __name__ == '__main__':
    main()
