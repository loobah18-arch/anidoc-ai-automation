# Edit Quality v2 Changes (`edit-quality-v2`)

Summary of pipeline fixes addressing all 19 quality issues identified in runs 74, 82 (`S1E22`), 84 (`S3E02`), and 105 (`S5E02`).

## 1. Visual Action Filtering (`edit/action_check.py`, `edit/auto.py`)
- Added `edit/action_check.py` using the shared `ViT-B-32` (`charvis.model()`) CLIP model to score shots and frames against calibrated combat/aura vs. calm/title-card/credits prompts.
- Added post-drop `BAN_PROMPTS` (`back`, `hand`, `crying`, `scenery`) so passive close-ups and backs are excluded before cut selection.
- Added disk caching (`edit/work/action_cache.json`) keyed by `(ep, s, e)` and a `--calibrate` CLI mode.
- Added `expand_fight_scene`, `select_impact_pool`, `select_finisher`, and `ordered_slice_offsets` in `edit/action_check.py` (used by `edit/auto.py`) with `HERO_PROMPTS`/`WEAK_EDIT_PROMPTS` and expanded `BAN_PROMPTS` (`limb`, `distant`, `aftermath`, `pose`, `clutter`) to bridge starved same-episode fight windows, prevent impact-gate bypass on ~30-shot pools, avoid distant specks/limbs/static stares, center sub-slices on `pk_t`, and pick iconic close/medium hero finishers (`HERO_WEIGHT=0.75`, `ACTION_WEIGHT=0.85`).
- Updated `convo.py` `SAME_FIGHT_SHOTS=48` / `SAME_FIGHT_MAXPAD=120` and upgraded `auto.py` 480x270 readability filter for dark smudged frames and static non-human poses.

## 2. Same-Fight Guard & Episode Fallback (`edit/auto.py`, `edit/convo.py`)
- In `SAME_FIGHT` mode, `auto.py` compares `talk +/- 60s` against every 120s window (step 10s, `>= 12` shots) using better-half `act` scores.
- If another window in the episode beats `talk +/- 60s` by more than `ACTION_GAP` and passes `FIGHT_WIN_MIN_ACT`, `auto.py` switches `INCLUDE` to that real fight scene (e.g. `S3E02` `427-547s`).
- If no 120s window in the episode reaches `FIGHT_WIN_MIN_ACT` (e.g. calm episode `S5E02`), `auto.py` falls back to `FALLBACK_EPS` (`FALLBACK_CHAR_NAME` / `FALLBACK_CHAR_SLUG`) or `_series_auto_windows` fight scenes instead of cutting a flashback/talk into a fake fight AMV.

## 3. Drop-Edit Pacing, `4PZ0L5f8vmE` Beat Energy & Hold Discipline (`edit/auto.py`)
- Tuned drop-edit rhythm to keep the opening `55%` fast and beat-synced (1-beat cuts) before stepping into `<= 2.0s` top-20% hero holds (`85%` -> white-out climax) instead of stalling 60%+ of the edit on slow holds.
- Combined `REF_STYLE=animex` bloom grade and 2s white-out ending with `4PZ0L5f8vmE`-style beat transitions (`PRO_FX_ACCENTS=1`: `punch` zooms on beat cuts, phrase `whip` / `zoom` / `glitch` accents, `flash` + `shake` on drop & peak impacts, subtle beat `pulse` on holds).
- Guarded held/finisher cut start offsets (`auto.py`) against opening on empty sky (`scenery`/`distant`/`clutter`) and tightened severe framing bans (`distant`/`limb`/`scenery`/`aftermath`/`clutter`) in `action_check.py`.
- Capped every pre-final cut duration at `DROP_HOLD_MAX` (`<= 2.0s`, eliminating 4.3s penultimate hangs).
- Placed the final hero image hold explicitly at `fin_beat` (`~2.0s`, faded to white) with intermediate step cuts so penultimate gaps never exceed `max_hold_beats`.
- Restricted non-final `>= 2`-beat holds strictly to top-20% action/aura shots (`act >= ep_act_p80`), splitting excess holds back into 1-beat cuts.
- Enforced `>= 80%` of cuts above `ep_act_p70` (using non-overlapping `>= 2.0s` spaced sub-clips of `> 3.0s` combat shots when a single fight has fewer distinct cuts).
- Prevented repeat-spacing and shot-flow swaps from swapping non-top-20% shots into holds or moving the finisher out of the final slot.
- Exported `act`, `ep_act_p70`, `ep_act_p80`, `dur`, `card`, and `ban_drop` to `work/edit_plan.json` and wrote `work/credit_zones.json`.

## 4. Accurate On-Screen Character Presence, Fan Names, Questions, Titles, Descriptions & Tags (`edit/lore.json`, `edit/charvis.py`, `edit/meta_utils.py`, `edit/convo.py`, `edit/pipeline.py`)
- Added `"short"` fan-used names to all 42 entries in `edit/lore.json` (e.g. `Rengoku`, `Sukuna`, `Giyu`, `Yuta`).
- Raised `charvis.validate_refs()` broad-match drop threshold from `0.20` to `0.35` so main characters aren't dropped in multi-character scenes.
- Separated talked-about mentions from true direct address (`mu.detect_vocatives`), required `>= PRESENT_SHARE` (`0.15`) + episode research score (`CONV_TRUST_SCORE=2.5`) via `mu.present_characters`, and eliminated off-screen name leaks.
- Rewrote question generation (`convo.py`, `mu.validate_question` / `mu.fallback_question`) into high-engagement debate/ranking hooks (`rlHaCrP1xio` style, e.g., *"Is Giyu the strongest Water Hashira?"*) with a red accent power word via `mu.style_question_ass`, forbidding off-screen names, emojis, hyphenated jargon, and invalid "vs" prompts.
- Rewrote `edit/pipeline.py` title generation via Groq (`TITLE_GROQ=1`, preferring `openai/gpt-oss-120b`), `mu.validate_title`, and `mu.fallback_title`; formatted descriptions as whole sentences with single spaces (`<= 220` chars before hashtags); emitted `tags = [series, *on_screen_characters, 'animeedit', 'anime', 'phonk', 'amv', 'shorts']` in `out/meta.json`.
  - Note: `publish.py` keeps its existing upload-time franchise tag strip so `tests/test_autonomy_fixes.py` stays green without changes to `publish.py`.

## 5. Talk Captions, Speaker Diarization, Cutaways & Face Placement (`edit/convo.py`, `edit/meta_utils.py`)
- Reordered `convo.py` so vocal separation (`demucs` -> `VOICE`) and character presence run *before* speaker clustering and cutaway selection.
- Moved speaker diarization onto clean separated vocals at the sentence level (`mu.group_sentences`, `mu.smooth_speaker_turns`, `mu.split_and_merge_lines`) so one sentence keeps one colour and fragments `< 3` words merge cleanly.
- Fuzzy-corrected Whisper cast mishearings (`Gyuu-san` -> `Giyu-san`) via `mu.correct_cast_names` (`CAP_FUZZY_NAMES=1`).
- Clamped translated/transcribed word timings cleanly inside each segment (`mu.clamp_caption_lines_and_words`) so no two subtitle events ever overlap.
- Added `action_check` card filtering + `charvis.identify_frames` speaker/listener matching to `BROLL` cutaways (falling back to speaker zoom punch-in when no valid cutaway fits).
- Positioned captions dynamically below detected anime faces (`mu.choose_caption_y` on rendered `work/convo/video.mp4`), clear of both faces and the pinned question bar.
- Enforced `EDIT_LUFS=-13` (`TP=-2.5`) and tightened final `alimiter=limit=0.70` so AAC true peak stays safely `<= -1.0 dBTP`.

- Added `comedy` gag ban and empty wooden `room` ban to `action_check.py` (with `3`-sample opening/mid/tail scoring on `>=1.0s` shots and `-0.025` comedy guard against chibi gag false negatives), raised `convo.py` `SAME_FIGHT_SHOTS=84` and moved `auto.py`'s dark/soft/static filter `_filter_readable_shots` ahead of `select_impact_pool` (`_eff_keep` up to `32`, `FALLBACK_EPS` starvation top-up below `26`), and pre-screened both `FIN` and pre-final `>=2`-beat holds + cut openings via shared `_shot_slice_clean()` so empty rooms, dangling limbs, and chibi gags never sneak into holds or fast cuts.
- Fixed weird cuts and glitches in `convo.py`: raised `TALK_TIGHT_GAP=2.6`, `TALK_MAX_SHOT=4.8`, min talk cut length `>=0.85s`, required same-location adjacency (`<=10s` and `abs(lum_diff)<=22`) before inserting `BROLL` cutaways (else gentle `1.16x` punch-in), added visual saliency fallback + `[0.22..0.78]` safe clamp for extreme close-ups, tightened speaker turn stability (`best_s=0.22`, `min_gap_sec=1.4`), lowered subtitle min font floor `56->44` to eliminate width overflow retries, and added Groq Whisper ja->en idiom/nonsense proofreading via `mu.rebuild_words_for_segs`.

## 6. Hardened Quality Gate (`edit/gate.py`) & Workflow
- Set `GATE_TP_MAX` default to `-1.0` dBTP.
- Fixed `c_character` and `c_credits` (no silent skip when episode zones or topic character exist).
- Added `c_fight`, `c_holds`, `c_names`, and `c_meta`, plus simultaneous-overlap (`GATE_CAP_OVERLAP`) and face-overlap (`GATE_CAP_FACE`) checks in `c_captions`.
- Enabled `convo_ep` input + `rapidfuzz`/`pytest` installation + `pytest -q tests/` execution in `.github/workflows/shorts_pipeline.yml`, restricting `Save history and gate state` strictly to `main`.

## Environment Flags
| Flag | Default | Purpose |
|---|---:|---|
| `ACTION_CHECK` | `1` | Enable CLIP combat vs calm/card/ban scoring |
| `CARD_MAX` | `-0.06` | Max action score allowed before dropping card/text/credit shots |
| `ACTION_GAP` | `0.015` | Minimum action margin for switching `INCLUDE` to a better 120s fight window |
| `ACTION_WEIGHT` | `0.6` | Weight of z-scored CLIP `act` in shot impact formula |
| `FIGHT_WIN_MIN_ACT` | `0.045` | Minimum better-half action score required for a real 120s fight window |
| `TALK_FIGHT_ACT` | `0.035` | 75th-percentile talk `act` threshold for `"talking fight"` vs `"calm talk"` |
| `DROP_HOLD_MAX` | `2.0` | Maximum pre-final hold duration in seconds |
| `PRESENT_SHARE` | `0.15` | Minimum `identify()` frame share for visual presence |
| `CONV_TRUST_SCORE` | `2.5` | Minimum `research_cache` score to trust character presence / shared names |
| `CAP_FUZZY_NAMES` | `1` | Enable fuzzy cast name correction on subtitles & dialogue |
| `TITLE_GROQ` | `1` | Enable Groq title generation (prefers `openai/gpt-oss-120b`) |
| `GATE_TP_MAX` | `-1.0` | Maximum allowed Short true peak (dBTP) |
| `GATE_FIGHT` | `1` | Enable `c_fight` gate (`GATE_ACT_MIN=0.025`, `GATE_FIGHT_SHARE=0.70`, zero cards) |
| `GATE_HOLDS` | `1` | Enable `c_holds` gate (`GATE_HOLD_MAX=2.0`, top-20% action required on >=2-beat holds) |
| `GATE_NAMES` | `1` | Enable `c_names` gate (no off-screen names in title, question, or tags) |
| `GATE_META` | `1` | Enable `c_meta` gate (single-line complete sentences <= 220 chars) |
| `GATE_CAP_OVERLAP` | `1` | Fail on simultaneous caption events overlapping in time |
| `GATE_CAP_FACE` | `1` | Fail when caption box overlaps a detected anime face while clear space exists |
| `GATE_CHARACTER` | `1` | Enable `c_character` gate |
