import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from lazycatalog import catalog, config, offer
from lazycatalog.cache import Cache


_MISSING = object()


def make_ask(test, answers):
    def ask(label, languages):
        test.asked.append((label, list(languages)))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    return ask


class OfferTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.library = self.base / "library"
        self.library.mkdir()
        os.environ[config.CONFIG_ENV] = str(self.base / "config.json")
        self.cfg = dict(config.DEFAULTS,
                        library_path=str(self.library),
                        offer_subtitles=True,
                        subtitle_languages=["en"])
        self.asked = []
        self.notified = []

    def tearDown(self):
        os.environ.pop(config.CONFIG_ENV, None)
        self.tmp.cleanup()

    # -- helpers -------------------------------------------------------

    def record(self, key, title=None, year=2020, first_seen="2026-01-01",
               tech=_MISSING, external_subs=False, files=("movie.mkv",)):
        folder = self.library / key
        folder.mkdir(parents=True, exist_ok=True)
        for name in files:
            (folder / name).write_bytes(b"x")
        return {
            "key": key,
            "title": title or key,
            "year": year,
            "status": "ready",
            "first_seen": first_seen,
            "tech": {"subs": []} if tech is _MISSING else tech,
            "external_subs": external_subs,
        }

    def save_cache(self, records):
        cache = Cache(config.state_dir(self.cfg) / catalog.CACHE_NAME)
        for record in records:
            cache.put(record)
        cache.save()

    def write_state(self, payload):
        path = offer.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def read_state(self):
        return json.loads(offer.state_path().read_text(encoding="utf-8"))

    def notify(self, message):
        self.notified.append(message)

    # -- gating --------------------------------------------------------

    def test_disabled_does_nothing(self):
        self.save_cache([self.record("A")])
        self.cfg["offer_subtitles"] = False

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertFalse(offer.state_path().exists())
        self.assertEqual(self.asked, [])

    def test_unmounted_root_does_nothing(self):
        record = self.record("A")
        self.cfg["catalog_path"] = str(self.base / "catalog")
        (self.base / "catalog").mkdir()
        self.save_cache([record])
        self.cfg["library_path"] = str(self.base / "gone")

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertFalse(offer.state_path().exists())

    def test_empty_or_unready_cache_does_nothing(self):
        shown = offer.check(self.cfg, make_ask(self, []), self.notify)
        self.assertEqual(shown, 0)

        pending = self.record("A")
        pending["status"] = "pending"
        self.save_cache([pending])

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertFalse(offer.state_path().exists())

    def test_first_run_records_everything_and_asks_nothing(self):
        self.save_cache([self.record("A", first_seen="2026-01-02"),
                         self.record("B", first_seen="2026-01-01")])

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.read_state()["titles"], {
            "A": {"status": "existing"},
            "B": {"status": "existing"},
        })

    def test_unprobed_is_skipped_unrecorded_then_asked_when_probed(self):
        old = self.record("Old")
        records = [old]
        self.save_cache(records)
        offer.check(self.cfg, make_ask(self, []), self.notify)

        new = self.record("New", tech={})
        records.append(new)
        self.save_cache(records)

        shown = offer.check(self.cfg, make_ask(self, ["no"]), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(self.asked, [])
        self.assertNotIn("New", self.read_state()["titles"])

        new["tech"] = {"subs": []}
        self.save_cache(records)

        shown = offer.check(self.cfg, make_ask(self, ["no"]), self.notify)

        self.assertEqual(shown, 1)
        self.assertEqual(self.asked, [("New (2020)", ["en"])])
        self.assertEqual(self.read_state()["titles"]["New"], {"status": "declined"})

    # -- answers -------------------------------------------------------

    def test_decline_is_permanent(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A", title="Alpha")])
        fetched = []

        shown = offer.check(self.cfg, make_ask(self, ["no"]), self.notify,
                            fetch=lambda path, langs: fetched.append(path))

        self.assertEqual(shown, 1)
        self.assertEqual(fetched, [])
        self.assertEqual(self.read_state()["titles"]["A"], {"status": "declined"})

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(len(self.asked), 1)

    def test_later_is_retried_the_next_day_not_the_same_day(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A", title="Alpha")])

        shown = offer.check(self.cfg, make_ask(self, ["later"]), self.notify,
                            today=date(2026, 1, 1))
        self.assertEqual(shown, 1)
        self.assertEqual(self.read_state()["titles"]["A"],
                         {"status": "later", "retry_on": "2026-01-02"})

        shown = offer.check(self.cfg, make_ask(self, []), self.notify,
                            today=date(2026, 1, 1))
        self.assertEqual(shown, 0)

        shown = offer.check(self.cfg, make_ask(self, ["no"]), self.notify,
                            today=date(2026, 1, 2))
        self.assertEqual(shown, 1)
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self.read_state()["titles"]["A"], {"status": "declined"})

    def test_dialog_failure_stops_without_recording_the_title(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A")])

        with self.assertRaises(offer.DialogError):
            offer.check(self.cfg,
                        make_ask(self, [offer.DialogError("closed")]),
                        self.notify)

        self.assertNotIn("A", self.read_state()["titles"])

    # -- fetching ------------------------------------------------------

    def test_crash_in_fetch_does_not_re_ask(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A", title="Alpha")])

        def crash(path, languages):
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            offer.check(self.cfg, make_ask(self, ["yes"]), self.notify,
                        fetch=crash)

        self.assertEqual(self.read_state()["titles"]["A"], {"status": "not_found"})

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(len(self.asked), 1)

    def test_fetch_is_capped_at_25_files(self):
        self.write_state({"titles": {}})
        files = ["ep{:02d}.mkv".format(index) for index in range(30)]
        self.save_cache([self.record("Show", title="Show", files=files)])
        fetched = []

        def fake_fetch(path, languages):
            fetched.append(path)
            return True, "downloaded"

        shown = offer.check(self.cfg, make_ask(self, ["yes"]), self.notify,
                            fetch=fake_fetch)

        self.assertEqual(shown, 1)
        self.assertEqual(len(fetched), 25)
        self.assertEqual(self.read_state()["titles"]["Show"], {"status": "downloaded"})
        self.assertEqual(self.notified,
                         ["25 of 25 subtitles found for Show (2020)."])

    def test_one_file_success_notifies_without_a_count(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A", title="Alpha")])

        shown = offer.check(
            self.cfg, make_ask(self, ["yes"]), self.notify,
            fetch=lambda path, langs: (True, "downloaded"))

        self.assertEqual(shown, 1)
        self.assertEqual(self.read_state()["titles"]["A"], {"status": "downloaded"})
        self.assertEqual(self.notified, ["Subtitles ready for Alpha (2020)."])

    def test_no_download_reports_the_last_detail(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A", title="Alpha")])

        offer.check(self.cfg, make_ask(self, ["yes"]), self.notify,
                    fetch=lambda path, langs: (False, "nothing found"))

        self.assertEqual(self.read_state()["titles"]["A"], {"status": "not_found"})
        self.assertEqual(self.notified,
                         ["No subtitles downloaded for Alpha (2020): nothing found"])

    def test_titles_that_cannot_be_asked_are_left_unrecorded(self):
        self.write_state({"titles": {}})
        gone = self.record("Gone")
        incomplete = self.record("Incomplete", files=("movie.mkv.part",))
        no_video = self.record("NoVideo", files=("readme.txt",))
        self.save_cache([gone, incomplete, no_video])
        (self.library / "Gone" / "movie.mkv").unlink()
        (self.library / "Gone").rmdir()

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.read_state()["titles"], {})

    def test_stale_cache_sidecar_counts_as_having_subtitles(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record(
            "A", title="Alpha", tech={"subs": []}, external_subs=False,
            files=("movie.mkv", "movie.srt"))])

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.read_state()["titles"]["A"], {"status": "has_subs"})

    def test_embedded_subtitles_are_recorded_without_a_dialog(self):
        self.write_state({"titles": {}})
        self.save_cache([self.record("A", tech={"subs": ["eng"]})])

        shown = offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(shown, 0)
        self.assertEqual(self.read_state()["titles"]["A"], {"status": "has_subs"})

    # -- state file ----------------------------------------------------

    def test_corrupt_state_is_reported_and_left_untouched(self):
        path = offer.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        self.save_cache([self.record("A")])

        with self.assertRaises(offer.StateError):
            offer.check(self.cfg, make_ask(self, []), self.notify)

        self.assertEqual(self.asked, [])
        self.assertEqual(path.read_text(encoding="utf-8"), "{not json")

    # -- dialog --------------------------------------------------------

    def test_title_with_quotes_is_passed_as_an_argument(self):
        captured = {}

        def fake_run(command, **kwargs):
            captured["command"] = command
            return subprocess.CompletedProcess(
                command, 0, stdout=b"Download:false", stderr=b"")

        label = 'Bob\'s "Film"'
        with patch("lazycatalog.offer.subprocess.run", side_effect=fake_run):
            answer = offer.ask_dialog(label, ["en", "fr"])

        command = captured["command"]
        self.assertEqual(answer, "yes")
        self.assertEqual(command[0], "osascript")
        self.assertIn("on run argv", command[2])
        self.assertNotIn(label, command[2])
        self.assertEqual(command[3], "--")
        self.assertEqual(command[4], 'Bob\'s "Film" has no subtitles.\n'
                                     "Download English/fr subtitles?")

    def test_dialog_output_parsing(self):
        cases = [
            (b"Download:true", "later"),
            (b"No:false", "no"),
            (b"Download:false", "yes"),
        ]
        for output, expected in cases:
            with self.subTest(output=output):
                with patch("lazycatalog.offer.subprocess.run",
                           return_value=subprocess.CompletedProcess(
                               [], 0, stdout=output, stderr=b"")):
                    self.assertEqual(offer.ask_dialog("X", ["en"]), expected)

    @unittest.skipUnless(sys.platform == "darwin", "needs osascript")
    def test_script_reads_the_answer_back_from_a_real_dialog_record(self):
        # Only the window is faked: mocked output once hid a script that
        # failed on every click.
        for button, gave_up, expected in (("Download", "false", "Download:false"),
                                          ("No", "false", "No:false"),
                                          ("", "true", ":true")):
            script = re.sub(
                r"display dialog .*",
                '{{button returned:"{}", gave up:{}}}'.format(button, gave_up),
                offer.DIALOG_SCRIPT)
            done = subprocess.run(["osascript", "-e", script, "--", "x"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(done.stdout.decode().strip(), expected,
                             done.stderr.decode())

    def test_dialog_failures_raise_dialog_error(self):
        with patch("lazycatalog.offer.subprocess.run",
                   return_value=subprocess.CompletedProcess(
                       [], 1, stdout=b"", stderr=b"nope")):
            with self.assertRaises(offer.DialogError):
                offer.ask_dialog("X", ["en"])

        with patch("lazycatalog.offer.subprocess.run",
                   side_effect=OSError("no osascript")):
            with self.assertRaises(offer.DialogError):
                offer.ask_dialog("X", ["en"])

        with patch("lazycatalog.offer.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("osascript", 660)):
            with self.assertRaises(offer.DialogError):
                offer.ask_dialog("X", ["en"])

    # -- LaunchAgent ---------------------------------------------------

    def test_plist_contents(self):
        found = "/usr/local/Cellar/subliminal/bin/subliminal"
        with patch("lazycatalog.offer.shutil.which", return_value=found):
            data = offer.build_plist()

        self.assertEqual(data["Label"], "com.lazy-catalog.offer")
        self.assertEqual(data["ProgramArguments"],
                         [sys.executable, "-m", "lazycatalog", "offer"])
        self.assertEqual(data["WorkingDirectory"],
                         str(Path(offer.__file__).resolve().parent.parent))
        self.assertEqual(data["EnvironmentVariables"]["LAZY_CATALOG_CONFIG"],
                         str(config.config_path()))
        self.assertEqual(data["EnvironmentVariables"]["PATH"].split(":"), [
            "/usr/local/Cellar/subliminal/bin",
            "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
        self.assertTrue(data["RunAtLoad"])
        self.assertEqual(data["StartInterval"], 300)
        self.assertEqual(data["StandardErrorPath"],
                         str(Path.home() / "Library" / "Logs"
                             / "lazy-catalog-offer.log"))

    def test_install_writes_the_plist_and_bootstraps_it(self):
        agents = self.base / "LaunchAgents"
        logs = self.base / "Logs"
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout=b"")

        with patch("lazycatalog.offer.launch_agents_dir", return_value=agents), \
                patch("lazycatalog.offer.log_path",
                      return_value=logs / offer.LOG_NAME), \
                patch("lazycatalog.offer.subprocess.run", side_effect=fake_run):
            ok, detail = offer.install()

        self.assertTrue(ok)
        path = agents / "{}.plist".format(offer.LABEL)
        self.assertEqual(detail, str(path))
        with path.open("rb") as fh:
            data = plistlib.load(fh)
        self.assertEqual(data["Label"], offer.LABEL)
        self.assertEqual(calls[0], ["launchctl", "bootout",
                                    "gui/{}/{}".format(os.getuid(), offer.LABEL)])
        self.assertEqual(calls[1][:2], ["launchctl", "bootstrap"])
        self.assertEqual(calls[1][3], str(path))

    def test_install_reports_a_bootstrap_failure(self):
        agents = self.base / "LaunchAgents"

        with patch("lazycatalog.offer.launch_agents_dir", return_value=agents), \
                patch("lazycatalog.offer.log_path",
                      return_value=self.base / "log"), \
                patch("lazycatalog.offer.subprocess.run",
                      return_value=subprocess.CompletedProcess(
                          [], 1, stdout=b"already loaded", stderr=b"")):
            ok, detail = offer.install()

        self.assertFalse(ok)
        self.assertEqual(detail, "already loaded")

    def test_uninstall_removes_the_plist(self):
        agents = self.base / "LaunchAgents"
        agents.mkdir()
        path = agents / "{}.plist".format(offer.LABEL)
        path.write_text("plist", encoding="utf-8")
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        with patch("lazycatalog.offer.launch_agents_dir", return_value=agents), \
                patch("lazycatalog.offer.subprocess.run", side_effect=fake_run):
            ok, detail = offer.uninstall()

        self.assertTrue(ok)
        self.assertEqual(detail, str(path))
        self.assertFalse(path.exists())
        self.assertEqual(calls[0], ["launchctl", "bootout",
                                    "gui/{}/{}".format(os.getuid(), offer.LABEL)])

    def test_uninstall_when_absent_says_so(self):
        with patch("lazycatalog.offer.launch_agents_dir",
                   return_value=self.base / "LaunchAgents"), \
                patch("lazycatalog.offer.subprocess.run",
                      return_value=subprocess.CompletedProcess([], 0)):
            ok, detail = offer.uninstall()

        self.assertTrue(ok)
        self.assertEqual(detail, "nothing installed")


if __name__ == "__main__":
    unittest.main()
