"""Pure-Python text, character presence, metadata, and caption timing helpers.

Shared across convo.py, pipeline.py, gate.py, and unit tests without importing
heavy audio/video/CLIP libraries.
"""
from difflib import SequenceMatcher
import os
import re

try:
    from rapidfuzz import fuzz as _rf_fuzz
except Exception:
    _rf_fuzz = None


_DASH_RE = re.compile(r'[\u2010-\u2015\u2212\uFE58\uFE63\uFF0D]')
_HON_LIST = ('san', 'sama', 'kun', 'chan', 'senpai', 'sensei', 'dono')
_HON_RE = r'(?:-(?:' + '|'.join(_HON_LIST) + r'))?'
_SENT_END_RE = re.compile(r'["\'\u201d\u2019)\]\s]+$')
_EMOJI_RE = re.compile(
    r'[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0000FE0F]+',
    flags=re.UNICODE,
)

# Common English words that must never be fuzzy-replaced by short cast aliases
# like "rui", "maki", "todo", "ino", "mei", "mai", "doki", "toji", "gojo".
_COMMON_EN = set(
    'a about above after again against all also always am an and another any anyone '
    'anything are around as ask asked asks at away back bad be because been before '
    'being believe between big body both brother but by call called came can cannot '
    'cant captain come could course cursed curses dark day dead death deep defeat '
    'defeated demon demons did do does doing domain done dont down dragon each eat '
    'eating else even ever every everyone everything excuse fast feel fight fighting '
    'find finger fingers first flash flame follow for force forced form forms from '
    'full gain game get getting give given go goes going gone good got great had hand '
    'hands hard has have he head hear heard hello help her here hey hi high him himself '
    'his hold holding home human humans i if in inside instead into is isnt it its just '
    'keep kill killed kind king know known land last lead leader learn leave left less '
    'let lets life light like listen little live long look looking lord lost lot love '
    'made main make making man many mark master may me mean might mind mine moment more '
    'most move much must my name named need never new next night no none normal not '
    'nothing now of off often oh oi okay on once one only onto open or other others '
    'our out over own pain part past people person place plan play please plot plotting '
    'power powers protect pull push put question quite rain rather read ready real really '
    'reason right room round ruin ruined run said same saw say says scene school see '
    'seen sense sets shall she should show shows side since sister sit sitting situation '
    'slayer sleep small smile smiling so some someone something sometime sometimes son '
    'soon sorcerer sorry soul speak stand standing stay still stop strong stronger such '
    'sure sword swords take taken taking talk talking tell telling tells than thank '
    'thanks that thats the their them then there these they thing things think thinking '
    'this those though thought through tight time times to today together told too took '
    'touch train trust try trying turn turned twice under understand unless until up upon '
    'use used uses using very wait waiting walk wall want wants was water way we well '
    'went were what when where whether which while who whom whose why will wind with '
    'within without wont word words work world worse worst would wrong yes yesterday '
    'breathing curses domain expansion hashira kakushi kasugai nichirin shikigami shinobi sorcery tsuguko '
    'yet yo you your yours yourself'.split()
)


def normalize_dashes(text: str) -> str:
    return _DASH_RE.sub('-', text or '')


def _fuzzy_ratio(a: str, b: str) -> float:
    if _rf_fuzz is not None:
        return float(_rf_fuzz.ratio(a, b))
    return SequenceMatcher(None, a, b).ratio() * 100.0


def _roman_norm(s: str) -> str:
    return re.sub(r'[^a-z0-9 ]+', '', (s or '').lower()).replace('ou', 'o').replace('uu', 'u').strip()


def canonical_known_names(
    series_lore: dict | None,
    research_names: dict | None = None,
    ident_votes: dict | None = None,
) -> dict[str, list[str]]:
    """Build {canonical_name: [aliases...]} merging duplicate spellings into lore entries."""
    out: dict[str, list[str]] = {}
    lore = series_lore or {}
    for nm, d in lore.items():
        als = [nm] + list((d or {}).get('names', [])) + nm.split()
        out[nm] = list(dict.fromkeys(a for a in als if a))

    def _find_canon(candidate: str, extra_als: list[str]) -> str | None:
        c_norm = _roman_norm(candidate)
        c_toks = set(c_norm.split())
        for canon, als in out.items():
            cn = _roman_norm(canon)
            ct = set(cn.split())
            if c_norm == cn or (c_toks and c_toks <= ct) or (ct and ct <= c_toks):
                return canon
            if len(c_toks) >= 2 and c_toks == ct:
                return canon
            for a in als:
                if _roman_norm(a) == c_norm and len(c_norm) >= 4:
                    return canon
        return None

    for src in (research_names or {}), {k: [k] for k in (ident_votes or {})}:
        for nm, al in src.items():
            al_list = list(al or [])
            canon = _find_canon(nm, al_list)
            if canon:
                merged = out[canon] + [nm] + al_list
                out[canon] = list(dict.fromkeys(a for a in merged if a))
            else:
                als = [nm] + al_list + nm.split()
                out[nm] = list(dict.fromkeys(a for a in als if a))
    return out


def _canon_token_map(known_names: dict[str, list[str]], lore_series: dict | None = None):
    """Return (exact_map, bare_candidates, hon_candidates) for cast name correction."""
    exact: dict[str, str] = {}
    bare: dict[str, str] = {}
    hon_cands: dict[str, str] = {}
    lore = lore_series or {}

    for nm, als in (known_names or {}).items():
        tok_canon = {p.lower(): p for p in nm.split() if len(p) >= 2}
        short = (lore.get(nm) or {}).get('short', '')
        if short:
            tok_canon[short.lower()] = short
        all_a = []
        for a in list(als) + nm.split():
            a_s = (a or '').strip()
            if len(a_s) < 3 or ' ' in a_s:
                continue
            all_a.append(a_s)
        for a_s in all_a:
            low = a_s.lower()
            canon = tok_canon.get(low, a_s if a_s[0].isupper() else a_s.title())
            exact.setdefault(low, canon)
            if len(low) >= 4 and low not in _COMMON_EN:
                bare.setdefault(low, canon)
            for h in _HON_LIST:
                exact.setdefault(f'{low}-{h}', f'{canon}-{h}')
                hon_cands.setdefault(f'{low}-{h}', f'{canon}-{h}')
                hon_cands.setdefault(f'{low}{h}', f'{canon}-{h}')
    return exact, bare, hon_cands


def correct_cast_names(
    text: str,
    known_names: dict[str, list[str]],
    lore_series: dict | None = None,
    ratio_min: float = 80.0,
    enabled: bool = True,
) -> str:
    """Fix Whisper mishearings of cast names (e.g. Gyuu-san -> Giyu-san) via rapidfuzz."""
    text = normalize_dashes(text or '')
    if not enabled or not text.strip() or not known_names:
        return text
    exact, bare, hon_cands = _canon_token_map(known_names, lore_series)
    toks = text.split(' ')
    out = []
    hon_tail_re = re.compile(r'^(.*?)(?:-(san|sama|kun|chan|senpai|sensei|dono)|(san|sama|kun|chan))$', re.I)

    for tok in toks:
        if not tok:
            out.append(tok)
            continue
        m = re.match(r'^([^\w]*)(.*?)([^\w]*)$', tok)
        if not m:
            out.append(tok)
            continue
        lead, mid, trail = m.groups()
        poss = ''
        pm = re.match(r"^(.*?)('s|’s)$", mid, re.I)
        if pm:
            mid, poss = pm.groups()
        low = mid.lower()
        if not mid or not re.search(r'[a-z]', low):
            out.append(tok)
            continue
        if low in exact:
            out.append(f'{lead}{exact[low]}{poss}{trail}')
            continue

        hm = hon_tail_re.match(mid)
        has_hon = bool(hm and (hm.group(2) or (hm.group(3) and len(hm.group(1)) >= 3)))
        if not has_hon:
            if not mid[0].isupper() or len(low) < 4 or low in _COMMON_EN:
                out.append(tok)
                continue
            pool = bare
        else:
            pool = hon_cands

        best_sc, best_rep = 0.0, None
        eff_min = ratio_min if has_hon else max(ratio_min, 86.0)
        for key, rep in pool.items():
            if abs(len(key) - len(low)) > (3 if has_hon else 2):
                continue
            sc = _fuzzy_ratio(low, key)
            if sc >= eff_min:
                # Prefer higher ratio, then closer length, then hyphenated match.
                rank = (sc, -abs(len(key) - len(low)), '-' in key)
                if best_rep is None or rank > best_sc:
                    best_sc, best_rep = rank, rep
        if best_rep is not None:
            out.append(f'{lead}{best_rep}{poss}{trail}')
        else:
            out.append(tok)
    return ' '.join(out)


def _split_sentence_clauses(text: str) -> list[str]:
    text = normalize_dashes(text or '')
    parts = [p.strip() for p in re.split(r'(?<=[.!?])\s+', text) if p.strip()]
    return parts or ([text.strip()] if text.strip() else [])


def detect_vocatives(
    sentences,
    known_names: dict[str, list[str]],
    alias_owner_fn=None,
) -> list[str]:
    """Return canonical character names spoken TO (vocative) in the talk.

    Matches direct address ("Okkotsu, I need...", "..., Tanjiro!", "Hey Giyu-san, ...",
    "Tanjiro!") while ignoring talked-about mentions ("instead of Rengoku-san",
    "could have defeated Muzan", "tell Giyu-san", "uses Fushiguro", "Sukuna is...").
    """
    if isinstance(sentences, str):
        sent_list = _split_sentence_clauses(sentences)
    else:
        sent_list = []
        for s in sentences or []:
            sent_list.extend(_split_sentence_clauses(s))

    greet_re = re.compile(
        r'(?:^|[.!?]\s*)(?:hey|oi|yo|hi|hello|listen|look|wait|please|sorry|excuse me|thank you|thanks|come on|hold on)[,!\s]*$',
        re.I,
    )
    bad_before_comma_re = re.compile(
        r'\b(?:named|called|known as|instead of|like|such as|my brother|my sister|my friend|the boy|the girl|the demon|the sorcerer)\s*,\s*$',
        re.I,
    )
    bad_after_comma_re = re.compile(
        r'^\s*,\s*(?:who|whom|whose|which|is|was|are|were|has|had|will|would|could|should|did|does|can|may|might)\b',
        re.I,
    )
    bad_after_greet_re = re.compile(
        r'^\s+(?:is|was|are|were|has|had|will|would|could|should|can|did|does|said|told)\b',
        re.I,
    )

    counts: dict[str, int] = {}
    for sent in sent_list:
        s_clean = sent.strip()
        for nm, als in (known_names or {}).items():
            # Longest aliases first so "Ryomen Sukuna" matches before "Sukuna".
            cand_als = sorted(
                {a.strip() for a in list(als) + nm.split() if a and len(a.strip()) >= 3},
                key=len,
                reverse=True,
            )
            matched_nm = False
            for a in cand_als:
                if alias_owner_fn and not alias_owner_fn(a, nm):
                    continue
                rx = re.compile(rf'\b{re.escape(a)}{_HON_RE}\b', re.I)
                for m in rx.finditer(s_clean):
                    before = s_clean[:m.start()]
                    after = s_clean[m.end():]
                    if re.match(r"^(?:'s|’s|-\w+)", after):
                        continue
                    b_strip = before.strip()
                    a_strip = after.strip()

                    # 1. Standalone call: "Tanjiro!", "Giyu-san?"
                    if not b_strip and re.fullmatch(r'[!?.\s]*', a_strip):
                        if re.search(r'[!?]', a_strip) or len(s_clean.split()) <= 2:
                            matched_nm = True
                            break
                    # 2. Clause-initial address: "Okkotsu, I need...", "Hey Giyu-san, wait."
                    if (not b_strip or greet_re.search(before)) and (
                        (after.startswith(',') and not bad_after_comma_re.match(after))
                        or re.match(r'^\s*[!?]', after)
                    ):
                        matched_nm = True
                        break
                    # 3. Direct greeting without comma: "Hey Tanjiro watch out"
                    if greet_re.search(before) and not bad_after_greet_re.match(after) and (
                        not a_strip or a_strip[0] in ',!?. ' or after.startswith(' ')
                    ):
                        if a_strip and not re.match(r'^[!?.,]', a_strip):
                            # Require attention word directly before the name.
                            if re.search(r'\b(?:hey|oi|yo|listen|look|wait|please|sorry|thank you|thanks)\s+$', before, re.I):
                                matched_nm = True
                                break
                        else:
                            matched_nm = True
                            break
                    # 4. Clause-final vocative: "..., Tanjiro!", "Hold on, Giyu-san."
                    if before.rstrip().endswith(',') and not bad_before_comma_re.search(before):
                        if re.match(r'^\s*[!?.]+(?:\s|$)', after) or not a_strip:
                            matched_nm = True
                            break
                        if re.match(r'^\s*,\s*\S+', after) and not bad_after_comma_re.match(after):
                            # Parenthetical address: "Wait, Tanjiro, listen!"
                            if re.search(r'(?:^|[.!?]\s*)(?:hey|oi|yo|wait|listen|look|please|sorry|no|yes)\s*,\s*$', before, re.I):
                                matched_nm = True
                                break
                if matched_nm:
                    break
            if matched_nm:
                counts[nm] = counts.get(nm, 0) + 1
    return sorted(counts, key=lambda n: -counts[n])


def present_characters(
    sentences,
    ident_res: dict | None,
    known_names: dict[str, list[str]],
    present_share: float = 0.15,
    ep_trust_fn=None,
    alias_owner_fn=None,
) -> list[str]:
    """Characters genuinely present in the scene: vocative OR >= present_share of identify() frames."""
    vocs = detect_vocatives(sentences, known_names, alias_owner_fn=alias_owner_fn)
    votes = (ident_res or {}).get('votes') or {}
    frames = max(1, int((ident_res or {}).get('frames') or sum(votes.values()) or 1))
    top_v = max(votes.values(), default=0)
    run_v = sorted(votes.values(), reverse=True)[1] if len(votes) > 1 else 0

    seen = []
    for nm, cnt in sorted(votes.items(), key=lambda kv: -kv[1]):
        share = cnt / frames
        if share < present_share:
            continue
        if nm not in vocs and ep_trust_fn is not None:
            is_clear_dominant = share >= 0.35 or (cnt == top_v and share >= 0.30 and (top_v / max(1, run_v)) >= 1.6)
            if not ep_trust_fn(nm, is_clear_dominant):
                continue
        seen.append(nm)

    # Combine: characters both vocative and seen, then vocative, then highest visual votes.
    merged = list(dict.fromkeys([n for n in vocs if n in seen] + vocs + seen))
    return merged[:3]


def display_name(
    full_name: str,
    talk_text: str = '',
    lore_series: dict | None = None,
    known_names: dict[str, list[str]] | None = None,
) -> str:
    """Fan-used display name: alias actually said in talk -> lore.json short -> lore names[0]."""
    if not full_name:
        return ''
    lore = (lore_series or {}).get(full_name) or {}
    cands = []
    for a in list(lore.get('names') or []) + list((known_names or {}).get(full_name) or []) + full_name.split():
        a_s = (a or '').strip()
        if len(a_s) >= 3 and ' ' not in a_s and a_s.lower() not in {x.lower() for x in cands}:
            cands.append(a_s)

    if talk_text:
        t_norm = normalize_dashes(talk_text)
        best = None
        for a in cands:
            hits = len(re.findall(rf'\b{re.escape(a)}{_HON_RE}\b', t_norm, re.I))
            if hits:
                # Format canonical capitalization (prefer full_name token casing else title case).
                tok_map = {p.lower(): p for p in full_name.split()}
                nice = tok_map.get(a.lower(), a.title())
                score = (hits, a.lower() == (lore.get('short') or '').lower(), len(a))
                if best is None or score > best[0]:
                    best = (score, nice)
        if best is not None:
            return best[1]

    if lore.get('short'):
        return str(lore['short'])
    if lore.get('names'):
        tok_map = {p.lower(): p for p in full_name.split()}
        first_alias = lore['names'][0]
        return tok_map.get(first_alias.lower(), first_alias.title())
    return full_name


def off_screen_name(
    text: str,
    present_names: list[str],
    known_names: dict[str, list[str]],
) -> str | None:
    """Return the first off-screen character name/alias mentioned in `text`, else None."""
    tl = normalize_dashes(text or '').lower()
    here_l = {h.lower() for h in (present_names or [])}
    here_words = set()
    for h in present_names or []:
        for w in h.lower().split():
            here_words.add(w)
        for a in (known_names or {}).get(h, []):
            for w in a.lower().split():
                here_words.add(w)

    for nm, als in (known_names or {}).items():
        if nm.lower() in here_l:
            continue
        # Skip duplicate Jikan spellings whose tokens match a present character.
        nm_words = {w for w in nm.lower().split() if len(w) >= 3}
        if nm_words and nm_words <= here_words:
            continue
        for a in list(als) + nm.split():
            a_l = normalize_dashes(a or '').lower().strip()
            if len(a_l) < 3 or a_l in here_words or a_l in _COMMON_EN:
                continue
            if re.search(rf'\b{re.escape(a_l)}{_HON_RE}\b', tl):
                return nm
    return None


def clean_question(q: str) -> str | None:
    q = normalize_dashes(q or '')
    q = re.sub(r'[\r\n"\u201c\u201d*#{}\\]+', ' ', q).strip()
    q = re.sub(r'\s+', ' ', q)
    q = re.sub(r'^(question|q)\s*[:\-]\s*', '', q, flags=re.I).strip()
    if not q:
        return None
    if not q.endswith('?'):
        q = q.rstrip('.!') + '?'
    return q


def validate_question(
    q: str,
    present_names: list[str],
    known_names: dict[str, list[str]],
) -> tuple[bool, str]:
    q_clean = clean_question(q)
    if not q_clean:
        return False, 'empty question'
    if _EMOJI_RE.search(q_clean):
        return False, 'emojis not allowed in question'
    words_no_q = q_clean.rstrip('?').strip().split()
    if not 4 <= len(words_no_q) <= 8:
        return False, f'word count {len(words_no_q)} outside 4-8'
    if len(q_clean) > 60:
        return False, f'question length {len(q_clean)} > 60'
    # Reject hyphenated jargon (e.g. "Sukuna-possessed").
    if re.search(r'[a-zA-Z0-9]-[a-zA-Z0-9]', q_clean):
        return False, 'hyphenated jargon not allowed'
    bad = off_screen_name(q_clean, present_names, known_names)
    if bad:
        return False, f'names off-screen character {bad}'
    if len(present_names or []) < 2 and re.search(
        r'\b(?:vs\.?|versus|who\s+(?:would\s+)?wins?|between\b.*\band\b)\b', q_clean, re.I
    ):
        return False, 'versus question with fewer than two on-screen characters'
    return True, ''


_Q_ACCENT_WORDS = (
    'STRONGEST', 'WEAKEST', 'STRONGER', 'SURPASS', 'SURPASSED', 'SURVIVE',
    'BEAT', 'BEATS', 'STOP', 'ALONE', 'WIN', 'WINS', 'WRONG', 'RIGHT',
    'TRUTH', 'TRULY', 'ACTUALLY', 'FASTER', 'HOLDING', 'FAKE', 'REAL',
    'FATAL', 'MISTAKE', 'UNSTOPPABLE', 'DOMAIN', 'LIMITS', 'LIMIT', 'POWER',
    'TOP', 'INSANE', 'DANGEROUS', 'GREATEST', 'EVER',
)


def style_question_ass(
    question_text: str,
    wrap_chars: int = 18,
    accent_bgr: str = '&H002626FF&',
    base_bgr: str = '&H00FFFFFF&',
) -> tuple[str, list[str]]:
    """Wrap uppercase pinned question cleanly and tint one debate/power word in accent color."""
    words = (question_text or '').upper().split()
    rows: list[list[str]] = []
    cur: list[str] = []
    cur_len = 0
    for w in words:
        add_len = len(w) if not cur else 1 + len(w)
        if cur and cur_len + add_len > wrap_chars:
            rows.append(cur)
            cur = [w]
            cur_len = len(w)
        else:
            cur.append(w)
            cur_len += add_len
    if cur:
        rows.append(cur)

    flat = [(r_i, w_i, tok) for r_i, row in enumerate(rows) for w_i, tok in enumerate(row)]
    target = None
    for r_i, w_i, tok in flat:
        clean_tok = re.sub(r'[^A-Z0-9]', '', tok)
        if clean_tok in _Q_ACCENT_WORDS:
            target = (r_i, w_i)
            break
    if target is None and flat:
        # Fall back to longest substantive word (>=4 chars) for visual punch.
        cand = max(
            flat,
            key=lambda x: (len(re.sub(r'[^A-Z0-9]', '', x[2])), x[0] == 0),
        )
        if len(re.sub(r'[^A-Z0-9]', '', cand[2])) >= 4:
            target = (cand[0], cand[1])

    ass_rows = []
    plain_rows = [' '.join(row) for row in rows]
    for r_i, row in enumerate(rows):
        styled = []
        for w_i, tok in enumerate(row):
            if target == (r_i, w_i):
                styled.append(f'{{\\1c{accent_bgr}}}{tok}{{\\1c{base_bgr}}}')
            else:
                styled.append(tok)
        ass_rows.append(' '.join(styled))
    return '\\N'.join(ass_rows), plain_rows


def fallback_question(display_names: list[str], talk_is_fight: bool = False, rng=None) -> str:
    import random
    r = rng or random
    if not display_names:
        pool = (
            ['Is this the strongest technique yet?', 'Could anyone actually survive this?', 'Was he holding back all along?']
            if talk_is_fight
            else ['Was this the right decision?', 'Did they actually go too far?', 'Is anyone stronger than this?']
        )
        return r.choice(pool)
    who = display_names[0]
    pool = [
        f'Is {who} truly the strongest here?',
        f'Did {who} just surpass everyone here?',
        f'Was {who} holding back all along?',
        f'Was {who} actually right here?',
    ]
    if talk_is_fight and len(display_names) >= 2:
        pool.append(f'Who really wins: {display_names[0]} or {display_names[1]}?')
    return r.choice(pool)


def validate_title(
    title: str,
    present_names: list[str],
    known_names: dict[str, list[str]],
    strip_fn=None,
) -> tuple[bool, str, str]:
    t = normalize_dashes(title or '')
    t = re.sub(r'[\r\n"\u201c\u201d*#]+', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    if strip_fn is not None:
        t = strip_fn(t)
    if not t:
        return False, 'empty title', ''
    emojis = _EMOJI_RE.findall(t)
    if len(emojis) > 1:
        return False, f'too many emojis ({len(emojis)})', t
    if len(t) > 60:
        return False, f'title length {len(t)} > 60', t
    words_only = _EMOJI_RE.sub('', t).strip().split()
    if not 3 <= len(words_only) <= 8:
        return False, f'word count {len(words_only)} outside 3-8', t
    # Never claim who said a line (speaker attribution can be wrong).
    if re.search(r'\b(?:says|said|tells|told|asks|asked|admits|confesses)\b', t, re.I):
        return False, 'claims who says a line', t
    bad = off_screen_name(t, present_names, known_names)
    if bad:
        return False, f'names off-screen character {bad}', t
    return True, '', t


def fallback_title(display_names: list[str], talk_is_fight: bool = False, rng=None) -> str:
    import random
    r = rng or random
    who = display_names[0] if display_names else ''
    if talk_is_fight:
        if who:
            return r.choice([
                f'{who} goes all out 🥶',
                f'{who} battle IQ is unreal 🔥',
                f'This {who} clash goes crazy 😳',
            ])
        return r.choice([
            'This fight goes crazy 😳',
            'Wait for that final drop 🔥',
            'This battle hits different 🥶',
        ])
    if who:
        return r.choice([
            f'This {who} scene hits hard 🥶',
            f'{who} never expected this moment 😳',
            f'Why this {who} talk hurts 🔥',
        ])
    return r.choice([
        'This conversation hits different 🥶',
        'Every word here hits hard 🔥',
        'The tension before the storm 😳',
    ])


def build_description(
    talk_text_or_sentences,
    max_chars: int = 220,
    hashtags: str = '#animeedit #anime #phonk #shorts',
    strip_fn=None,
) -> str:
    """Join whole sentences from the talk with single spaces, <= max_chars, then hashtags."""
    if isinstance(talk_text_or_sentences, str):
        raw = talk_text_or_sentences
    else:
        raw = ' '.join(str(x).strip() for x in (talk_text_or_sentences or []) if str(x).strip())
    raw = normalize_dashes(raw)
    raw = re.sub(r'\s+', ' ', raw).strip()
    if strip_fn is not None:
        raw = re.sub(r'\s+', ' ', strip_fn(raw)).strip()

    # Extract only complete sentences ending with . ! or ?
    sents = [m.group(0).strip() for m in re.finditer(r'[^.!?]+[.!?]+', raw) if m.group(0).strip()]
    chosen = []
    for s in sents:
        cand = ' '.join(chosen + [s])
        if len(cand) <= max_chars:
            chosen.append(s)
        else:
            break
    body = ' '.join(chosen).strip()
    if not body and sents:
        # First sentence alone exceeds max_chars: trim cleanly at word boundary with period.
        words = sents[0].rstrip('.!?').split()
        cur = ''
        for w in words:
            nxt = (cur + ' ' + w).strip()
            if len(nxt) + 1 > max_chars:
                break
            cur = nxt
        body = (cur.rstrip(',;:-') + '.') if cur else sents[0][:max_chars - 1].rstrip() + '.'
    elif not body and raw:
        body = raw[:max_chars - 1].rstrip('.!?,;:- ') + '.'

    if body and body[-1] not in '.!?':
        body = body.rstrip(',;:- ') + '.'
    return f'{body}\n\n{hashtags}'.strip() if body else hashtags


def build_tags(
    series_key: str,
    present_names: list[str],
    lore_series: dict | None = None,
    series_short: str = '',
) -> list[str]:
    """Build ordered tags: series, on-screen characters, animeedit, anime, phonk, amv, shorts."""
    tags = []
    s_tag = re.sub(r'\W+', '', (series_short or series_key or '').lower())
    if s_tag:
        tags.append(s_tag)
    lore = lore_series or {}
    for nm in present_names or []:
        short = (lore.get(nm) or {}).get('short') or ''
        c_tag = re.sub(r'\W+', '', (short or nm).lower())
        if c_tag and c_tag not in tags:
            tags.append(c_tag)
    for base in ('animeedit', 'anime', 'phonk', 'amv', 'shorts'):
        if base not in tags:
            tags.append(base)
    return tags


def group_sentences(words: list[dict]) -> list[list[dict]]:
    """Group words into whole sentences (ending with .!? or separated by >0.8s gaps)."""
    sents, cur = [], []
    for w in words:
        if cur and (
            _SENT_END_RE.sub('', cur[-1]['w'])[-1:] in '.!?'
            or w['s'] - cur[-1]['e'] > 0.8
        ):
            sents.append(cur)
            cur = []
        cur.append(w)
    if cur:
        sents.append(cur)
    return sents


def smooth_speaker_turns(
    sentences: list[list[dict]],
    raw_spk: list[int],
    min_gap_sec: float = 1.0,
) -> list[int]:
    """Smooth speaker labels per sentence so speaker cannot change mid-sentence or within 1 s."""
    if not sentences:
        return []
    spk = [int(s) for s in raw_spk]
    # 1. Enforce no speaker switch across silences shorter than min_gap_sec.
    for i in range(1, len(sentences)):
        gap = sentences[i][0]['s'] - sentences[i - 1][-1]['e']
        if spk[i] != spk[i - 1] and gap < min_gap_sec:
            spk[i] = spk[i - 1]
    # 2. Enforce minimum turn dwell of min_gap_sec (remove brief A -> B -> A islands).
    changed = True
    while changed and len(spk) >= 3:
        changed = False
        i = 0
        while i < len(spk):
            j = i
            while j + 1 < len(spk) and spk[j + 1] == spk[i]:
                j += 1
            dur = sentences[j][-1]['e'] - sentences[i][0]['s']
            if dur < min_gap_sec and (i > 0 or j + 1 < len(spk)):
                target = spk[i - 1] if i > 0 else spk[j + 1]
                for k in range(i, j + 1):
                    spk[k] = target
                changed = True
                break
            i = j + 1
    return spk


def split_and_merge_lines(
    sentences: list[list[dict]],
    sent_speakers: list[int],
    max_words: int = 5,
    max_chars: int = 22,
    min_words: int = 3,
) -> tuple[list[list[dict]], list[int]]:
    """Split each sentence into caption lines and merge < min_words fragments with same-speaker neighbours."""
    lines, spk = [], []
    for sent, s_id in zip(sentences, sent_speakers):
        cur = []
        for w in sent:
            if cur and (
                len(cur) >= max_words
                or sum(len(x['w']) for x in cur) >= max_chars
                or w['s'] - cur[-1]['e'] > 0.6
                or (cur[-1]['w'][-1:] in '.?!,' and len(cur) >= min_words)
            ):
                lines.append(cur)
                spk.append(s_id)
                cur = []
            cur.append(w)
        if cur:
            lines.append(cur)
            spk.append(s_id)

    # Merge any fragment under `min_words` into an adjacent line of the same speaker.
    changed = True
    while changed:
        changed = False
        for i in range(len(lines)):
            if len(lines[i]) >= min_words:
                continue
            can_left = i > 0 and spk[i - 1] == spk[i]
            can_right = i + 1 < len(lines) and spk[i + 1] == spk[i]
            if not can_left and not can_right:
                continue
            if can_left and can_right:
                gap_l = lines[i][0]['s'] - lines[i - 1][-1]['e']
                gap_r = lines[i + 1][0]['s'] - lines[i][-1]['e']
                # Prefer smaller silence gap, breaking ties toward shorter neighbour.
                use_left = (gap_l, len(lines[i - 1])) <= (gap_r, len(lines[i + 1]))
            else:
                use_left = can_left
            if use_left:
                lines[i - 1] = lines[i - 1] + lines[i]
            else:
                lines[i + 1] = lines[i] + lines[i + 1]
            lines.pop(i)
            spk.pop(i)
            changed = True
            break
    return lines, spk


def _q01(t: float) -> float:
    return round(max(0.0, float(t)) * 100.0) / 100.0


def clamp_caption_lines_and_words(
    lines: list[list[dict]],
    to_out_fn,
    piece_end_out_fn,
    total_conv: float,
    hook: float = 0.0,
    tail_pad: float = 0.35,
) -> list[dict]:
    """Compute centisecond-exact, strictly non-overlapping line and word intervals.

    Returns list of dicts: {line_idx, start, end, tokens, word_spans: [(a, b), ...]}.
    Every word event stays strictly inside [start, end] and line N+1 starts >= line N end.
    """
    if not lines:
        return []
    out = []
    prev_end = 0.0
    max_end = _q01(total_conv + hook)

    for li, ln in enumerate(lines):
        if not ln:
            continue
        raw_start = _q01(to_out_fn(ln[0]['s']) + hook)
        line_start = max(prev_end, raw_start)
        next_start = _q01(to_out_fn(lines[li + 1][0]['s']) + hook) if li + 1 < len(lines) else max_end
        cap_end = min(
            _q01(to_out_fn(ln[-1]['e']) + tail_pad + hook),
            _q01(piece_end_out_fn(ln[0]['s']) + hook),
            next_start,
            max_end,
        )
        line_end = max(line_start, cap_end)
        if line_end <= line_start:
            # Extremely tight overlap: borrow at least 0.04s up to max_end if possible.
            line_end = min(max_end, _q01(line_start + 0.04))
            if line_end <= line_start:
                continue

        n = len(ln)
        raw_starts = [_q01(to_out_fn(w['s']) + hook) for w in ln]
        spans = []
        cur_a = line_start
        for k in range(n):
            min_rem = 0.01 * (n - k - 1)
            max_b_here = max(cur_a + 0.01, _q01(line_end - min_rem))
            if k == n - 1:
                cur_b = line_end
            else:
                nxt_s = raw_starts[k + 1]
                cur_b = max(cur_a + 0.01, min(nxt_s, max_b_here))
                cur_b = _q01(cur_b)
            if cur_b <= cur_a:
                cur_b = _q01(min(line_end, cur_a + 0.01))
            spans.append((cur_a, cur_b))
            cur_a = cur_b
        # Ensure final word reaches line_end cleanly when space remained.
        if spans and spans[-1][1] < line_end:
            spans[-1] = (spans[-1][0], line_end)
        spans = [(a, b) for a, b in spans if b > a]
        if not spans:
            continue
        prev_end = spans[-1][1]
        out.append(dict(line_idx=li, start=spans[0][0], end=prev_end, spans=spans))
    return out


def choose_caption_y(
    frame_h: int,
    cap_h: float,
    face_box: tuple[int, int, int, int] | None = None,
    default_frac: float = 0.72,
    safe_top_frac: float = 0.05,
    safe_bot_frac: float = 0.90,
    question_bottom: float = 0.0,
    pad: int = 16,
) -> int:
    """Place caption centre Y below the detected face box while staying in the safe area."""
    safe_top = max(frame_h * safe_top_frac, question_bottom + 8.0)
    safe_bot = frame_h * safe_bot_frac
    half = cap_h / 2.0
    min_y = safe_top + half
    max_y = max(min_y, safe_bot - half)

    y0 = min(max(frame_h * default_frac, min_y), max_y)
    if face_box is None:
        return int(round(y0))

    _, fy, _, fh = face_box
    f_top, f_bot = float(fy), float(fy + fh)
    # Does y0 overlap the face box?
    if (y0 - half) < (f_bot + pad) and (y0 + half) > (f_top - pad):
        y_below = f_bot + pad + half
        if y_below <= max_y:
            return int(round(max(y_below, min_y)))
        y_above = f_top - pad - half
        if y_above >= min_y:
            return int(round(min(y_above, max_y)))
        # Neither side clears completely: choose whichever maximizes distance from face center.
        return int(round(max_y if (max_y - f_bot) >= (f_top - min_y) else min_y))
    return int(round(y0))


def rebuild_words_for_segs(
    segs: list[dict],
    words: list[dict],
    sel_indices: list[int],
    new_texts: list[str],
    known_names: dict[str, list[str]] | None = None,
    lore_series: dict | None = None,
    fuzzy_names: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Apply proofread segment translations cleanly while preserving [s, e] timestamps and word spans."""
    if not sel_indices or len(sel_indices) != len(new_texts):
        return segs, words
    out_segs = [dict(g) for g in segs]
    replaced_spans: dict[int, list[dict]] = {}
    for idx_pos, seg_k in enumerate(sel_indices):
        if not 0 <= seg_k < len(out_segs):
            continue
        g = out_segs[seg_k]
        raw_t = normalize_dashes(str(new_texts[idx_pos] or '')).strip()
        raw_t = re.sub(r'\s+', ' ', raw_t)
        if not raw_t:
            continue
        if fuzzy_names and known_names:
            raw_t = correct_cast_names(raw_t, known_names, lore_series, ratio_min=80.0, enabled=True)
        old_len = max(6, len(g.get('t') or ''))
        if len(raw_t) > max(90, int(old_len * 2.2)):
            continue
        g['t'] = raw_t
        toks = raw_t.split()
        a0, a1 = float(g['s']), max(float(g['s']) + 0.08 * max(1, len(toks)), float(g['e']))
        wts = [len(t) + 2 for t in toks]
        tot_w = float(sum(wts) or 1)
        acc = 0.0
        seg_words = []
        for tok, wt in zip(toks, wts):
            w_s = a0 + (a1 - a0) * (acc / tot_w)
            acc += wt
            w_e = a0 + (a1 - a0) * (acc / tot_w)
            seg_words.append(dict(w=tok, s=w_s, e=max(w_s + 0.04, w_e), seg=g['id']))
        replaced_spans[g['id']] = seg_words

    if not replaced_spans:
        return out_segs, words
    out_words = []
    seen_rep = set()
    for w in words:
        sid = w.get('seg')
        if sid in replaced_spans:
            if sid not in seen_rep:
                out_words.extend(replaced_spans[sid])
                seen_rep.add(sid)
        else:
            out_words.append(dict(w))
    return out_segs, out_words


def load_groq():
    """Load narrate.py::_groq without executing module-level narrate.py code."""
    import ast
    import json
    import urllib.request
    narrate_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'narrate.py')
    tree = ast.parse(open(narrate_path, encoding='utf-8').read())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_groq')
    ns = dict(json=json, os=os, re=re, urllib=urllib)
    exec(compile(ast.Module([fn], []), narrate_path, 'exec'), ns)
    return ns['_groq']
