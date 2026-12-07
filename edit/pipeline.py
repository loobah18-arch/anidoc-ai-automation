"""One Short per run: conversation Shorts only (drop-locked AMV edit from edit/convo.py, same as convo_short.yml).
   STYLE=convo (default, also 'auto'); STYLE=narrated must be asked for explicitly (old quote/rhyme style, off by default).
   Writes out/meta.json (file, style, title, description, tags) for the upload step."""
import json, os, random, re, subprocess, sys, glob, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import meta_utils as mu
hist_path = os.path.join(HERE, 'history.json')
hist = json.load(open(hist_path)) if os.path.exists(hist_path) else {}
styles = hist.get('styles', [])
want = (os.environ.get('STYLE') or 'convo').strip().lower()
style = 'narrated' if want == 'narrated' else 'convo'      # convo only unless narrated is explicitly forced
print('style this run:', style, '| last:', styles[-1]['style'] if styles else None, flush=True)

os.makedirs(os.path.join(ROOT, 'out'), exist_ok=True)
before = set(glob.glob(os.path.join(ROOT, 'out', '*.mp4')))
script = 'convo.py' if style == 'convo' else 'narrate.py'
subprocess.run([sys.executable, os.path.join(HERE, script)], check=True, cwd=HERE)
new = sorted(set(glob.glob(os.path.join(ROOT, 'out', '*.mp4'))) - before, key=os.path.getmtime)
if not new:
    raise SystemExit('no Short was written')
video = new[-1]

info = json.load(open(os.path.join(HERE, 'work', 'convo', 'convo.json')))
ep = info.get('ep', '')
series_key = ep.split(':')[0]
series = series_key.replace('-', ' ').title()
lines = [l['t'] for l in info.get('lines', [])]
rng = random.Random()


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
    if series_key:
        clean = re.escape(series_key.replace('-', ' ').strip())
        joined = re.escape(series_key.replace('-', '').strip())
        patterns.extend([rf"\b{clean}\b", rf"\b{joined}\b", rf"#{joined}\b"])
    cleaned = text
    for pat in patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"#(?=\s|$)", "", cleaned)
    return re.sub(r"[ \t]+", " ", cleaned).strip()


if style == 'narrated':
    char, mode = info.get('character'), info.get('mode')
    lore = json.load(open(os.path.join(HERE, 'lore.json'))).get(series_key, {})
    first = char.split()[0] if (char and char.lower() not in series_key.replace('-', ' ').lower()) else None
    if mode == 'character' and char in lore:
        t_opts = [f'Who is {char}? 🤯', f'{char} explained in 20 seconds 🔥']
        if first:
            t_opts.append(f"{first}'s power is unreal 😳")
        title = rng.choice(t_opts)
        desc = f"{char}'s power, explained.\n\n{lore[char]['power']}"
    else:
        t_opts = ['This edit goes hard 🔥', 'This fight hits different 🥶', 'This quote hits hard 🥶']
        if first:
            t_opts.append(f'{first} hits different 🥶')
        title = rng.choice(t_opts)
        desc = ' '.join(lines)
else:
    lore = json.load(open(os.path.join(HERE, 'lore.json'))).get(series_key, {}) if os.path.exists(os.path.join(HERE, 'lore.json')) else {}
    _rc_chars = {}
    try:
        _rc_chars = json.load(open(os.path.join(HERE, 'research_cache.json'))).get(series_key, {}).get('characters', {})
    except Exception:
        pass
    present_chars = list(info.get('on_screen') or [])
    if not present_chars and info.get('title_name') and not info.get('topic_guess', False):
        present_chars = [info['title_name']]
    talk_text = info.get('talk_text') or ' '.join(lines)
    talk_is_fight = bool(info.get('talk_is_fight', False))
    question_txt = info.get('question') or ''
    known_names = mu.canonical_known_names(
        lore,
        {nm: [nm] for nm in _rc_chars},
        {nm: 1 for nm in present_chars if nm},
    )
    present_display = list(info.get('on_screen_display') or [])
    if not present_display and present_chars:
        present_display = [mu.display_name(nm, talk_text=talk_text, lore_series=lore, known_names=known_names) for nm in present_chars]

    base_title = None
    if os.environ.get('TITLE_GROQ', '1') != '0':
        _prev_mdl = os.environ.get('GROQ_MODEL')
        try:
            os.environ['GROQ_MODEL'] = os.environ.get('TITLE_GROQ_MODEL', 'openai/gpt-oss-120b')
            groq = mu.load_groq()
            _who_txt = ', '.join(present_display) if present_display else 'none'
            for attempt in range(2):
                out, mdl = groq(
                    f"Anime: {series}. Scene type: {'combat fight' if talk_is_fight else 'emotional/story talk (not a fight)'}.\n"
                    f"On-screen characters (use ONLY these fan names if naming anyone): {_who_txt}.\n"
                    f"Dialogue: {talk_text}\n"
                    f"Top question: {question_txt}\n\n"
                    "Write ONE compelling YouTube Shorts title matching what viewers actually see.\n"
                    "Rules:\n"
                    "- 3 to 8 words total, <= 60 characters, at most ONE emoji.\n"
                    "- Use ONLY on-screen character names from the list above; NEVER name any off-screen character.\n"
                    "- NEVER claim who spoke a line (no says/said/tells/asks/admits).\n"
                    "- NEVER describe a fight if Scene type is emotional/story talk.\n"
                    "- No quotes, no hashtags. Reply with the title only.",
                    temperature=0.6 if attempt == 0 else 0.4,
                    system='You write accurate, scroll-stopping YouTube Shorts titles.',
                )
                cand = (out or '').strip().splitlines()[0] if (out or '').strip() else ''
                ok, why, cleaned_t = mu.validate_title(cand, present_chars, known_names, strip_fn=strip_anime_names)
                if ok:
                    base_title = cleaned_t
                    print(f'title ({mdl}): {base_title}', flush=True)
                    break
                print(f'title rejected ({why}): {cand}', flush=True)
        except Exception as ex:
            print('title groq skipped:', ex, flush=True)
        finally:
            if _prev_mdl is None:
                os.environ.pop('GROQ_MODEL', None)
            else:
                os.environ['GROQ_MODEL'] = _prev_mdl
    if not base_title:
        base_title = mu.fallback_title(present_display, talk_is_fight=talk_is_fight, rng=rng)
    title = strip_anime_names(base_title)
    if not title or title.lower() == '#shorts':
        title = 'This scene hits different 🥶'
    title = title[:60].strip() + ' #shorts'

    SERIES_SHORT = {'demon-slayer-kimetsu-no-yaiba': 'demonslayer', 'jujutsu-kaisen': 'jujutsukaisen'}
    tags = mu.build_tags(series_key, present_chars, lore_series=lore, series_short=SERIES_SHORT.get(series_key, ''))
    desc = mu.build_description(
        talk_text, max_chars=220, hashtags='#animeedit #anime #phonk #shorts', strip_fn=strip_anime_names,
    )

if style == 'narrated':
    title = strip_anime_names(title)
    if not title or title.lower() == '#shorts':
        title = 'This fight goes crazy 😳'
    title = title[:90] + ' #shorts'
    tags = ['shorts', 'anime', 'animeedit', 'phonk', 'amv']
    if info.get('character'):
        c_clean = re.sub(r'\W+', '', str(info['character']).lower())
        if c_clean and c_clean not in ('demonslayer', 'demonslayerkimetsunoyaiba', 'jujutsukaisen', 'jjk', series_key.replace('-', '')):
            tags.append(c_clean)
    desc = strip_anime_names(desc)
    desc = f"{desc}\n\n#animeedit #anime #phonk #shorts"
    present_chars = [info.get('character')] if info.get('character') else []
    present_display = present_chars
    talk_is_fight = False
    question_txt = ''

styles.append(dict(style=style, ep=ep, file=os.path.basename(video), time=time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())))
hist = json.load(open(hist_path)) if os.path.exists(hist_path) else {}   # the render may have updated it
hist['styles'] = styles[-200:]
json.dump(hist, open(hist_path, 'w'), indent=1)
meta = dict(
    file=video, style=style, ep=ep, title=title, description=desc, tags=tags,
    character_name=info.get('character_name'), on_screen=present_chars,
    on_screen_display=present_display, talk_is_fight=talk_is_fight, question=question_txt,
)
json.dump(meta, open(os.path.join(ROOT, 'out', 'meta.json'), 'w'), indent=1, ensure_ascii=False)
print('meta', json.dumps(meta, ensure_ascii=False), flush=True)
