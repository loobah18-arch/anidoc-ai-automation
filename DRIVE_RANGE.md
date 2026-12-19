# Drive range-fetch (only download the parts AniDoc actually reads)

AniDoc used to download **whole episodes** anonymously with `gdown` on every run. Repeated
full downloads can trip Google Drive’s public per-file download quota (“Too many users have
viewed or downloaded this file recently”), which killed a test render on 2026-12-19.

Inspired by gameplay-walkthrough-shorts, `edit/drive_range.py` instead:

1. Starts a local read-only `rclone serve http` of the Drive folder on the runner
   (authenticated as the Drive owner).
2. Episode inputs become `http://127.0.0.1:<port>/<path>` URLs. FFmpeg/OpenCV range-seek
   against that server, so only the bytes actually read cross the network
   (shot windows are seeked by timestamp; scans sample frames; nothing is saved whole).

## Owner setup (one time, per repo)

GitHub secrets are per-repo. In **this** repo’s settings add:

- `RCLONE_CONFIG` — the contents of an rclone config file whose remote is named `gdrive`
  (type `drive`; a read-only scope is enough). Create it once with `rclone config`
  (Google account sign-in in a browser), then paste the file contents as the secret value.
  The same Drive login can be reused here; the folder is passed separately
  (`DRIVE_FOLDER`, already set in the workflows).

Until that secret exists, range-fetch stays **off automatically** and every workflow
falls back to the previous full-download behaviour, unchanged.

## Switches

- `RANGE_FETCH=1` + `RCLONE_CONFIG` present + `rclone` binary installed → range mode.
  The workflows set `RANGE_FETCH=1` and install rclone (non-fatally) on this branch.
- Anything missing → fallback to local `src/*.mp4` files (previous behaviour).

## Verified behaviour

- With the secret set, the run log prints `range-fetch: rclone serve up at ...`.
- Without it, renders proceed exactly as before.
