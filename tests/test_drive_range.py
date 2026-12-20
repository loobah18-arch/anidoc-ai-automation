import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "edit"))

import drive_range


class TestParseListing(unittest.TestCase):
    def test_filters_videos_and_maps_fields(self):
        data = [
            {"ID": "abc", "Name": "Show S01E01.mp4", "Path": "JJK/Show S01E01.mp4", "Size": 123},
            {"ID": "def", "Name": "notes.txt", "Path": "notes.txt", "Size": 10},
            {"ID": "ghi", "Name": "clip.MKV", "Path": "clip.MKV", "Size": 0},
        ]
        out = drive_range.parse_listing(data)
        self.assertEqual([v["id"] for v in out], ["abc", "ghi"])
        self.assertEqual(out[0]["path"], "JJK/Show S01E01.mp4")
        self.assertEqual(out[0]["name"], "Show S01E01.mp4")

    def test_empty(self):
        self.assertEqual(drive_range.parse_listing(None), [])
        self.assertEqual(drive_range.parse_listing([]), [])


class TestQuotePath(unittest.TestCase):
    def test_spaces_quoted_slashes_kept(self):
        self.assertEqual(drive_range.quote_path("JJK/Show S01E01.mp4"), "JJK/Show%20S01E01.mp4")


class TestConfigPath(unittest.TestCase):
    def tearDown(self):
        drive_range._CFG_PATH = ""
        os.environ.pop("RCLONE_CONFIG", None)
        os.environ.pop("RUNNER_TEMP", None)

    def test_unset_env_gives_empty(self):
        os.environ.pop("RCLONE_CONFIG", None)
        drive_range._CFG_PATH = ""
        self.assertEqual(drive_range.rclone_config_path(), "")

    def test_writes_config_once(self):
        with tempfile.TemporaryDirectory() as td:
            os.environ["RCLONE_CONFIG"] = "[gdrive]\ntype = drive\n"
            os.environ["RUNNER_TEMP"] = td
            drive_range._CFG_PATH = ""
            p = drive_range.rclone_config_path()
            self.assertTrue(p.endswith("rclone.conf"))
            self.assertEqual(open(p).read(), "[gdrive]\ntype = drive")   # env text is stripped before writing


class TestSourceUrl(unittest.TestCase):
    def setUp(self):
        self._old_enabled = drive_range.enabled
        self._old_ensure = drive_range.ensure_serving
        drive_range._LISTING = [{"id": "abc", "name": "Show S01E01.mp4", "path": "JJK/Show S01E01.mp4", "size": 1}]
        drive_range._LISTING_FOLDER = "folder1"

    def tearDown(self):
        drive_range.enabled = self._old_enabled
        drive_range.ensure_serving = self._old_ensure
        drive_range._LISTING = None
        drive_range._LISTING_FOLDER = ""

    def test_disabled_returns_empty(self):
        os.environ.pop("RANGE_FETCH", None)
        # enabled() is the real one here after restore in tearDown order; force via env only
        drive_range.enabled = self._old_enabled
        self.assertEqual(drive_range.source_url("show:S1E01", {"show:S1E01": {"drive_id": "abc"}}), "")

    def test_enabled_builds_quoted_url(self):
        drive_range.enabled = lambda: True
        drive_range.ensure_serving = lambda folder_id=None: "http://127.0.0.1:18080"
        url = drive_range.source_url("show:S1E01", {"show:S1E01": {"drive_id": "abc"}}, folder_id="folder1")
        self.assertEqual(url, "http://127.0.0.1:18080/JJK/Show%20S01E01.mp4")

    def test_unknown_id_returns_empty(self):
        drive_range.enabled = lambda: True
        drive_range.ensure_serving = lambda folder_id=None: "http://127.0.0.1:18080"
        self.assertEqual(drive_range.source_url("show:S1E99", {"show:S1E99": {"drive_id": "zzz"}}, folder_id="folder1"), "")

    def test_name_match_when_id_missing_from_listing(self):
        drive_range.enabled = lambda: True
        drive_range.ensure_serving = lambda folder_id=None: "http://127.0.0.1:18080"
        drive_range._LISTING = [{"id": "xyz", "name": "Show S01E99.mp4", "path": "sub/Show S01E99.mp4", "size": 1}]
        url = drive_range.source_url("show:S1E99", {"show:S1E99": {"drive_id": "zzz", "name": "Show S01E99.mp4"}}, folder_id="folder1")
        self.assertEqual(url, "http://127.0.0.1:18080/sub/Show%20S01E99.mp4")

    def test_probe_fallback_when_listing_empty(self):
        drive_range.enabled = lambda: True
        drive_range.ensure_serving = lambda folder_id=None: "http://127.0.0.1:18080"
        drive_range._LISTING = []
        old_probe = drive_range._probe_url
        drive_range._probe_url = lambda url: True
        try:
            url = drive_range.source_url("show:S1E99", {"show:S1E99": {"drive_id": "zzz", "name": "Show S01E99.mp4"}}, folder_id="folder1")
        finally:
            drive_range._probe_url = old_probe
        self.assertEqual(url, "http://127.0.0.1:18080/Show%20S01E99.mp4")


class TestDownloadCmds(unittest.TestCase):
    def setUp(self):
        self._old_cfg = drive_range.rclone_config_path
        drive_range.rclone_config_path = lambda: "/tmp/rclone.conf"
        os.environ["DRIVE_FOLDER"] = "folder1"

    def tearDown(self):
        drive_range.rclone_config_path = self._old_cfg
        os.environ.pop("DRIVE_FOLDER", None)

    def test_listing_path_first_then_copyid(self):
        listing = [{"id": "abc", "name": "Show S01E01.mp4", "path": "JJK/Show S01E01.mp4", "size": 1}]
        cmds = drive_range.download_cmds("abc", "Show S01E01.mp4", "dst.mp4", listing=listing)
        self.assertEqual(cmds[0][2], "gdrive:JJK/Show S01E01.mp4")
        self.assertEqual(cmds[0][3], "dst.mp4")
        self.assertIn("copyid", cmds[-1])
        self.assertEqual(cmds[-1][4], "abc")

    def test_name_only_when_no_listing(self):
        cmds = drive_range.download_cmds("abc", "Show S01E01.mp4", "dst.mp4", listing=[])
        self.assertEqual(cmds[0][2], "gdrive:Show S01E01.mp4")

    def test_download_file_disabled_returns_false(self):
        self.assertFalse(drive_range.download_file("abc", "Show S01E01.mp4", "/nonexistent-dir/x.mp4"))


if __name__ == "__main__":
    unittest.main()
