# Drive fetching: authenticated rclone downloads (no public-quota dead-ends)

AniDoc used to download **whole episodes** anonymously with `gdown` on every run. Repeated
full downloads can trip Google Drive’s public per-file download quota (“Too many users have
viewed or downloaded this file recently”), which killed test renders on 2026-12-19.

## What changed (test branch)

`edit/drive_range.py` now provides authenticated fetching, modelled on
gameplay-walkthrough-shorts:

- **Primary path — authenticated download:** when `RANGE_FETCH=1` and `RCLONE_CONFIG`
  is present, `fetch()` in auto/convo/narrate (and the calibration helper in
  action_check) downloads episodes with `rclone copyto` as the Drive owner:
  fast parallel chunks, and reads count against the owner’s Drive API quota instead
  of the anonymous public-link per-file quota. If every rclone attempt fails, the
  previous `gdown` download runs unchanged as fallback.
- **Range-seek serve (retained, not used by scan stages):** `ensure_serving` /
  `source_url` can present the folder via a local `rclone serve http` so ffmpeg
  range-seeks single sections — the gameplay-walkthrough pattern, where the wanted
  section is known upfront. AniDoc’s talk/shot **scoring** stages grab hundreds of
  random-access frames; measured 2026-12-19 over the local server they slowed past
  the 150-minute job timeout, so those stages keep using local files from the
  authenticated download above. The serve helpers stay available for future
  single-cut jobs.

## Owner setup (one time, per repo) — ALREADY DONE for this repo

GitHub secrets are per-repo. This repo now has:

- `RCLONE_CONFIG` — contents of an rclone config file whose remote is named `gdrive`
  (added 2026-12-19 from the owner’s existing config on their phone; the folder is
  passed separately via `DRIVE_FOLDER` in the workflows).

Until that secret exists, fetching stays **off automatically** and every workflow
falls back to the previous full-download behaviour, unchanged. The workflows set
`RANGE_FETCH=1` and install rclone (non-fatally) on this branch.

## Verified behaviour

- With the secret set, the run log prints `range-fetch: downloaded via rclone (...)`.
- Without it, renders proceed exactly as before.
- Note: rclone warns its shared client ID will be heavily rate-limited from
  April 2027 — a self-owned Drive client ID is a future upgrade, not a blocker now.
