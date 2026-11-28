import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from lazycatalog import catalog, config, serve
from lazycatalog.cache import Cache, new_record


def make(root: Path, rel: str, size: int = 1024) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    return path


class ServeTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "TV"
        self.root.mkdir()
        make(self.root, "Her (2013)/Her.mp4")
        make(self.root, "Dogma (1999)/Dogma.mkv")
        make(self.root, "Outside/secret.mp4")   # sits outside the library below
        self.cfg = dict(config.DEFAULTS, library_path=str(self.root))
        catalog.update(self.cfg, settle_rounds=0)

        self.trashed = []
        self.server, self.url, self.token = serve.start(
            self.cfg, 0, trasher=self._fake_trash)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _fake_trash(self, path, trash_dir):
        self.trashed.append(path)
        return True, "Moved to {}".format(trash_dir)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def post(self, path, payload, token=None, origin=None):
        request = urllib.request.Request(
            self.url + path.lstrip("/"),
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "X-Lazy-Token": self.token if token is None else token},
            method="POST")
        if origin:
            request.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def cache(self):
        return Cache.load(config.state_dir(self.cfg) / catalog.CACHE_NAME)

    def contents(self):
        return (config.catalog_dir(self.cfg) / catalog.CONTENTS_NAME).read_text(
            encoding="utf-8")


class DeleteEndpointTest(ServeTestBase):
    def test_a_valid_key_is_moved_to_trash_and_dropped(self):
        status, body = self.post("delete", {"key": "Her (2013)"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.trashed[0].name, "Her (2013)")
        self.assertIsNone(self.cache().get("Her (2013)"))

    def test_without_the_token_nothing_is_deleted(self):
        status, _ = self.post("delete", {"key": "Her (2013)"}, token="wrong")
        self.assertEqual(status, 403)
        self.assertEqual(self.trashed, [])

    def test_a_foreign_origin_cannot_delete(self):
        status, _ = self.post("delete", {"key": "Her (2013)"},
                              origin="http://evil.example")
        self.assertEqual(status, 403)
        self.assertEqual(self.trashed, [])

    def test_a_same_origin_origin_is_accepted(self):
        origin = "http://" + urllib.parse.urlparse(self.url).netloc
        status, body = self.post("delete", {"key": "Her (2013)"}, origin=origin)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(len(self.trashed), 1)

    def test_a_path_passed_as_a_key_is_refused(self):
        for attempt in ("../Outside", "/etc", "Her (2013)/../../Outside"):
            with self.subTest(attempt=attempt):
                status, _ = self.post("delete", {"key": attempt})
                self.assertEqual(status, 409)
        self.assertEqual(self.trashed, [])

    def test_an_unknown_title_is_refused(self):
        status, body = self.post("delete", {"key": "Not Catalogued"})
        self.assertEqual(status, 409)
        self.assertIn("isn't in the catalogue", body["error"])

    def test_unknown_endpoints_are_not_served(self):
        for path in ("shutdown", "play"):
            with self.subTest(path=path):
                status, _ = self.post(path, {"key": "Her (2013)"})
                self.assertEqual(status, 404)


class WatchedEndpointTest(ServeTestBase):
    def test_a_watched_true_marks_the_cache_and_contents(self):
        status, body = self.post("watched", {"key": "Her (2013)", "watched": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIn("as seen", body["message"])
        self.assertTrue(self.cache().get("Her (2013)")["watched"])
        self.assertRegex(self.contents(), r"- \[x\].*Her")

    def test_a_watched_false_unmarks_the_title(self):
        self.post("watched", {"key": "Her (2013)", "watched": True})
        status, body = self.post("watched", {"key": "Her (2013)", "watched": False})
        self.assertEqual(status, 200)
        self.assertFalse(self.cache().get("Her (2013)")["watched"])
        self.assertRegex(self.contents(), r"- \[ \].*Her")

    def test_watched_must_be_a_json_bool(self):
        before = self.contents()
        status, _ = self.post("watched", {"key": "Her (2013)", "watched": "yes"})
        self.assertEqual(status, 400)
        self.assertFalse(self.cache().get("Her (2013)")["watched"])
        self.assertEqual(self.contents(), before)

    def test_an_unknown_key_is_refused(self):
        status, body = self.post("watched", {"key": "Nope", "watched": True})
        self.assertEqual(status, 409)
        self.assertIn("isn't in the catalogue", body["error"])

    def test_without_the_token_nothing_changes(self):
        status, _ = self.post("watched", {"key": "Her (2013)", "watched": True},
                              token="wrong")
        self.assertEqual(status, 403)
        self.assertFalse(self.cache().get("Her (2013)")["watched"])

    def test_a_live_lock_refuses_the_change(self):
        before = self.contents()
        lock_path = config.state_dir(self.cfg) / catalog.LOCK_NAME
        lock_path.write_text(str(os.getpid()), encoding="utf-8")
        try:
            status, body = self.post("watched",
                                     {"key": "Her (2013)", "watched": True})
        finally:
            lock_path.unlink(missing_ok=True)
        self.assertEqual(status, 409)
        self.assertIn("updating", body["error"])
        self.assertFalse(self.cache().get("Her (2013)")["watched"])
        self.assertEqual(self.contents(), before)

    def test_set_watched_keeps_a_hand_tick(self):
        path = config.catalog_dir(self.cfg) / catalog.CONTENTS_NAME
        lines = []
        for line in self.contents().splitlines():
            if "<!--k:Dogma (1999)-->" in line:
                line = line.replace("- [ ]", "- [x]", 1)
            lines.append(line)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        ok, message = catalog.set_watched(self.cfg, "Her (2013)", True)
        self.assertTrue(ok)
        self.assertIn("Her", message)
        self.assertTrue(self.cache().get("Her (2013)")["watched"])
        self.assertTrue(self.cache().get("Dogma (1999)")["watched"])
        contents = self.contents()
        self.assertRegex(contents, r"- \[x\].*Her")
        self.assertRegex(contents, r"- \[x\].*Dogma")


class PageTest(ServeTestBase):
    def html(self, cfg=None, lookup=None):
        server, url, _token = serve.start(cfg or self.cfg, 0, jellyfin_lookup=lookup)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                return response.read().decode()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_the_served_page_carries_the_token_and_seen_toggle(self):
        with urllib.request.urlopen(self.url, timeout=5) as response:
            html = response.read().decode()
        self.assertIn(self.token, html)
        self.assertIn("seen-toggle", html)

    def test_the_page_is_rendered_fresh_from_the_cache(self):
        with urllib.request.urlopen(self.url, timeout=5) as response:
            self.assertIn("Her", response.read().decode())

    def test_a_page_written_to_disk_has_no_token(self):
        path = catalog.write_web(self.cfg, [])
        text = path.read_text(encoding="utf-8")
        self.assertNotIn(self.token, text)
        self.assertIn('const TOKEN = "";', text)

    def test_an_id_gives_a_jellyfin_detail_link(self):
        cfg = dict(self.cfg, jellyfin_url="http://192.168.0.76:8096")
        html = self.html(cfg, lambda: {"Her (2013)": "abc"})
        self.assertIn("web/#/details?id=abc", html)

    def test_no_id_gives_a_jellyfin_search_link(self):
        cfg = dict(self.cfg, jellyfin_url="http://192.168.0.76:8096")
        html = self.html(cfg, lambda: {})
        self.assertIn("web/#/search?query=Her", html)


class PrimaryVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "TV"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self, key):
        cfg = dict(config.DEFAULTS, library_path=str(self.root))
        catalog.update(cfg, settle_rounds=0)
        cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME)
        return cache.get(key)

    def test_a_film_plays_its_largest_file(self):
        make(self.root, "Her (2013)/sample.mp4", 100)
        make(self.root, "Her (2013)/Her.mp4", 9999)
        self.assertEqual(self._record("Her (2013)")["video"], "Her (2013)/Her.mp4")

    def test_a_series_plays_its_earliest_episode_not_its_biggest(self):
        for ep, size in ((3, 9999), (1, 100), (2, 500)):
            make(self.root, "Show S01/Show.S01E{:02d}.mkv".format(ep), size)
        self.assertEqual(self._record("Show S01")["video"],
                         "Show S01/Show.S01E01.mkv")

    def test_specials_do_not_beat_season_one(self):
        """Season 0 is pilots and extras; starting a show means S01E01."""
        make(self.root, "Show/Season 00/Show.S00E01.Pilot.mkv", 100)
        make(self.root, "Show/Season 01/Show.S01E01.mkv", 100)
        make(self.root, "Show/Season 01/Show.S01E02.mkv", 100)
        self.assertEqual(self._record("Show")["video"],
                         "Show/Season 01/Show.S01E01.mkv")

    def test_specials_are_used_when_there_is_nothing_else(self):
        make(self.root, "Show/Season 00/Show.S00E01.Pilot.mkv", 100)
        self.assertEqual(self._record("Show")["video"],
                         "Show/Season 00/Show.S00E01.Pilot.mkv")

    def test_a_folder_with_no_video_has_no_playable_file(self):
        make(self.root, "Empty (2020)/readme.txt")
        self.assertIsNone(self._record("Empty (2020)")["video"])


if __name__ == "__main__":
    unittest.main()
