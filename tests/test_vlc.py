import plistlib
import tempfile
import unittest
import unicodedata
from pathlib import Path

from lazycatalog import vlc


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prefs = Path(self.tmp.name) / "org.videolan.vlc.plist"

    def tearDown(self):
        self.tmp.cleanup()

    def test_history_reads_both_plist_formats(self):
        first = Path("/TV/Season 01/Show.S01E01.mkv").as_uri()
        second = Path(unicodedata.normalize(
            "NFD", "/TV/My Show/Café.mkv")).as_uri()
        http = "http://example.com/stream.mkv"
        data = {
            "recentlyPlayedMediaList": [first, second, http, 42],
            "recentlyPlayedMedia": {first: 600, second: 1234, http: 9},
        }
        paths = [unicodedata.normalize("NFC", p) for p in (
            "/TV/Season 01/Show.S01E01.mkv", "/TV/My Show/Café.mkv")]
        positions = {paths[0]: 600, paths[1]: 1234}

        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            with self.subTest(fmt=fmt):
                with self.prefs.open("wb") as fh:
                    plistlib.dump(data, fh, fmt=fmt)
                self.assertEqual(vlc.history(self.prefs), (paths, positions))

    def test_a_missing_prefs_file_is_empty(self):
        self.assertEqual(vlc.history(self.prefs / "absent"), ([], {}))

    def test_garbage_bytes_are_empty(self):
        self.prefs.write_bytes(b"this is not a plist")
        self.assertEqual(vlc.history(self.prefs), ([], {}))


if __name__ == "__main__":
    unittest.main()
