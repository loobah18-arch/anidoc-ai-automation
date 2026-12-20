"""Authenticated Drive fetching via rclone (adapted from gameplay-walkthrough-shorts).

When RANGE_FETCH=1 and an RCLONE_CONFIG is present (repo secret; see DRIVE_RANGE.md), fetch() in
auto/convo/narrate downloads episodes with authenticated `rclone copyto` (fast parallel chunks, owner
Drive API quota) instead of anonymous public-link gdown downloads (per-file quota dead-ends).
When the switch or config is absent, enabled() is False and callers fall back to gdown, unchanged.

The rclone-serve range-seek helpers (ensure_serving/source_url) are retained from the gameplay
pattern, where one known section is cut with a single seek. AniDoc's scan-heavy stages were NOT
switched to serve URLs: measured 2026-12-19, hundreds of random-access frame grabs over the local
server slowed talk selection past the 150-minute job timeout, so scan/score stages use local files
from the authenticated download above.
"""
import atexit
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

_LOCK = threading.Lock()
_PROC = None
_BASE = ''
_CFG_PATH = ''
_LISTING = None
_LISTING_FOLDER = ''
FOLDER_DEFAULT = '1e5_IF3GRHNr315hP5zK_qlyfsKXm3Ox4'
VIDEO_EXT = ('.mp4', '.mkv', '.mov', '.webm', '.m4v', '.avi')


def rclone_config_path() -> str:
    """Write the RCLONE_CONFIG env text to a temp config file (once per process); '' when unset."""
    global _CFG_PATH
    if _CFG_PATH:
        return _CFG_PATH
    rc = (os.environ.get('RCLONE_CONFIG') or '').strip()
    if not rc:
        return ''
    cfg = os.path.join(os.environ.get('RUNNER_TEMP') or tempfile.gettempdir(), 'rclone.conf')
    try:
        existing = open(cfg).read()
    except Exception:
        existing = ''
    if existing != rc:
        with open(cfg, 'w') as f:
            f.write(rc)
    _CFG_PATH = cfg
    return cfg


def enabled() -> bool:
    return os.environ.get('RANGE_FETCH', '') == '1' and bool(rclone_config_path()) and bool(shutil.which('rclone'))


def parse_listing(data) -> list:
    """rclone lsjson output -> [{id, name, path, size}] for video files only. Pure helper (unit-tested)."""
    out = []
    for it in data or []:
        name = it.get('Name') or it.get('Path') or ''
        if not name.lower().endswith(VIDEO_EXT):
            continue
        out.append({'id': it.get('ID', ''), 'name': name.rsplit('/', 1)[-1],
                    'path': it.get('Path') or name, 'size': int(it.get('Size') or 0)})
    return out


def quote_path(path: str) -> str:
    return urllib.parse.quote(path, safe='/')


def list_videos(folder_id=None):
    """All videos under the Drive folder via rclone lsjson (cached per process). [] when unavailable.
    Failures are logged (stderr tail only) and a --recursive retry is attempted, because the
    runner's older rclone may default to a non-recursive listing."""
    global _LISTING, _LISTING_FOLDER
    folder = (folder_id or os.environ.get('DRIVE_FOLDER') or FOLDER_DEFAULT).strip()
    if _LISTING is not None and _LISTING_FOLDER == folder:
        return _LISTING
    if not enabled():
        return []
    remote = os.environ.get('GDRIVE_RCLONE_REMOTE', 'gdrive').strip() or 'gdrive'
    base_cmd = ['rclone', 'lsjson', f'{remote}:', '--config', rclone_config_path(),
                '--drive-root-folder-id', folder, '--files-only']
    videos = []
    for cmd in (base_cmd, base_cmd + ['--recursive']):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            if r.returncode == 0 and r.stdout.strip():
                videos = parse_listing(json.loads(r.stdout))
                if videos:
                    break
            else:
                print(f'range-fetch: lsjson failed (rc={r.returncode}): {(r.stderr or "")[-200:]}', flush=True)
        except Exception as ex:
            print(f'range-fetch: lsjson error: {ex}', flush=True)
    _LISTING, _LISTING_FOLDER = videos, folder
    return videos


def _probe_url(url: str) -> bool:
    """True when the serve answers a 1-byte range request for url (file exists at that path)."""
    try:
        req = urllib.request.Request(url, headers={'Range': 'bytes=0-1023'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read(16)
            return resp.status in (200, 206)
    except Exception:
        return False


def _alive(base: str) -> bool:
    try:
        with urllib.request.urlopen(base + '/', timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _stop():
    global _PROC
    if _PROC is not None:
        try:
            _PROC.terminate()
            _PROC.wait(timeout=3)
        except Exception:
            try:
                _PROC.kill()
            except Exception:
                pass
        _PROC = None


def ensure_serving(folder_id=None) -> str:
    """Start (once) a read-only rclone serve of the Drive folder; return its base URL or '' if unavailable."""
    global _PROC, _BASE
    if not enabled():
        return ''
    folder = (folder_id or os.environ.get('DRIVE_FOLDER') or FOLDER_DEFAULT).strip()
    with _LOCK:
        if _BASE and _alive(_BASE):
            return _BASE
        _stop()
        cfg = rclone_config_path()
        remote = os.environ.get('GDRIVE_RCLONE_REMOTE', 'gdrive').strip() or 'gdrive'
        port = 18080 + (os.getpid() % 400)
        cmd = ['rclone', 'serve', 'http', f'{remote}:', '--config', cfg,
               '--drive-root-folder-id', folder, '--addr', f'127.0.0.1:{port}', '--read-only']
        try:
            _PROC = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            return ''
        base = f'http://127.0.0.1:{port}'
        for _ in range(15):
            if _alive(base):
                _BASE = base
                atexit.register(_stop)
                print(f'range-fetch: rclone serve up at {base} (folder {folder})', flush=True)
                return base
            time.sleep(1)
        _stop()
        return ''


def download_cmds(file_id: str, name_hint: str, dest: str, folder_id=None, listing=None) -> list:
    """rclone copyto commands for one episode file, best first: by listing path (id match), then by
    listing path (name match), then by bare file name at the folder root, then backend copyid.
    Pure helper (unit-tested); download_file runs them in order."""
    cfg = rclone_config_path()
    remote = os.environ.get('GDRIVE_RCLONE_REMOTE', 'gdrive').strip() or 'gdrive'
    folder = (folder_id or os.environ.get('DRIVE_FOLDER') or FOLDER_DEFAULT).strip()
    listing = listing or []
    path = ''
    for v in listing:
        if file_id and v.get('id') == file_id:
            path = v.get('path', ''); break
    if not path and name_hint:
        for v in listing:
            if v.get('name') == name_hint:
                path = v.get('path', ''); break
    cmds = []
    seen = set()
    for p in (path, name_hint):
        if p and p not in seen:
            seen.add(p)
            cmds.append(['rclone', 'copyto', f'{remote}:{p}', dest, '--config', cfg,
                         '--drive-root-folder-id', folder])
    if file_id:
        cmds.append(['rclone', 'backend', 'copyid', f'{remote}:', file_id, dest, '--config', cfg,
                     '--drive-root-folder-id', folder])
    return cmds


def download_file(file_id: str, name_hint: str, dest: str, folder_id=None) -> bool:
    """Authenticated full download of one episode via rclone copyto (fast, parallel chunks, owner
    Drive API quota instead of the anonymous public-link quota). False when range-fetch is off or
    every attempt fails; callers then fall back to the existing gdown download."""
    if not enabled():
        return False
    d = os.path.dirname(dest)
    if d:
        os.makedirs(d, exist_ok=True)
    for cmd in download_cmds(file_id, name_hint, dest, folder_id, list_videos(folder_id)):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(dest) and os.path.getsize(dest) > 10_000_000:
            print(f'range-fetch: downloaded via rclone ({os.path.getsize(dest) // 1_000_000}MB) -> {dest}', flush=True)
            return True
        print(f'range-fetch: rclone download attempt failed: {(r.stderr or r.stdout or "")[-200:]}', flush=True)
        if os.path.exists(dest):
            try:
                os.remove(dest)
            except Exception:
                pass
    return False


def url_for_id(file_id: str, folder_id=None, name_hint: str = '') -> str:
    """Serve URL for a Drive file id, or '' when range-fetch is off/unavailable (caller falls back).
    Lookup order: listing by id, listing by exact file name, then a range-probe of the bare file
    name at the serve root (AniDoc episodes sit flat in the folder; this also covers a failed
    lsjson listing, e.g. Drive API rate limiting on the runner)."""
    if not enabled() or (not file_id and not name_hint):
        return ''
    base = ensure_serving(folder_id)
    if not base:
        return ''
    videos = list_videos(folder_id)
    for v in videos:
        if file_id and v.get('id') == file_id:
            return f"{base}/{quote_path(v['path'])}"
    if name_hint:
        for v in videos:
            if v.get('name') == name_hint:
                return f"{base}/{quote_path(v['path'])}"
        cand = f"{base}/{quote_path(name_hint)}"
        if _probe_url(cand):
            return cand
    return ''


def source_url(code: str, episodes: dict, folder_id=None) -> str:
    """Serve URL for an episode code via its drive_id, or '' (caller uses the local gdown file)."""
    ep = (episodes or {}).get(code) or {}
    return url_for_id(ep.get('drive_id', ''), folder_id, ep.get('name', ''))
