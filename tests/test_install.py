import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from lazycatalog import cli, config, install


class RootsDropinTest(unittest.TestCase):
    def test_dropin_lists_each_root(self):
        self.assertEqual(
            install.build_roots_dropin(
                [Path("/srv/media/movies"), Path("/srv/media/tv")]),
            "[Path]\n"
            "PathChanged=/srv/media/movies\n"
            "PathChanged=/srv/media/tv\n")


class InstallSystemTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dropin = (Path(self.tmp.name)
                       / "lazy-catalog-update.path.d" / "roots.conf")

    def tearDown(self):
        self.tmp.cleanup()

    def test_install_system_writes_dropin_and_reloads(self):
        roots = [Path("/srv/media/movies"), Path("/srv/media/tv")]
        with patch("lazycatalog.install._systemctl",
                   return_value=(0, "")) as systemctl:
            ok, _detail = install.install_system(roots, dropin=self.dropin)

        self.assertTrue(ok)
        self.assertEqual(
            self.dropin.read_text(),
            "[Path]\n"
            "PathChanged=/srv/media/movies\n"
            "PathChanged=/srv/media/tv\n")
        self.assertEqual([call.args[0] for call in systemctl.call_args_list],
                         [["daemon-reload"],
                          ["enable", "lazy-catalog-update.path"],
                          ["restart", "lazy-catalog-update.path"]])
        self.assertTrue(all(call.kwargs.get("user") is False
                            for call in systemctl.call_args_list))

    def test_install_system_replaces_previous_roots(self):
        old = [Path("/srv/media/movies"), Path("/srv/media/tv")]
        new = [Path("/srv/media/anime")]
        with patch("lazycatalog.install._systemctl", return_value=(0, "")):
            install.install_system(old, dropin=self.dropin)
            install.install_system(new, dropin=self.dropin)

        text = self.dropin.read_text()
        self.assertIn("PathChanged=/srv/media/anime", text)
        self.assertNotIn("/srv/media/movies", text)
        self.assertNotIn("/srv/media/tv", text)

    def test_uninstall_system_removes_dropin(self):
        self.dropin.parent.mkdir(parents=True)
        self.dropin.write_text("[Path]\nPathChanged=/srv/media\n")

        with patch("lazycatalog.install._systemctl",
                   return_value=(0, "")) as systemctl:
            ok, _detail = install.uninstall_system(dropin=self.dropin)

        self.assertTrue(ok)
        self.assertFalse(self.dropin.exists())
        self.assertFalse(self.dropin.parent.exists())
        self.assertIn(
            ["disable", "--now", "lazy-catalog-update.path"],
            [call.args[0] for call in systemctl.call_args_list])

    def test_uninstall_system_when_absent(self):
        with patch("lazycatalog.install._systemctl") as systemctl:
            ok, detail = install.uninstall_system(dropin=self.dropin)

        self.assertTrue(ok)
        self.assertEqual(detail, "nothing installed")
        systemctl.assert_not_called()


class CliSystemTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config_path = self.root / "config.json"
        self.output = io.StringIO()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_config(self, roots):
        self.config_path.write_text(json.dumps(
            {"library_paths": [str(root) for root in roots]}))

    def test_cli_system_requires_root(self):
        with patch("lazycatalog.cli.os.geteuid", return_value=1000), \
                patch("lazycatalog.install.install_system") as install_system, \
                redirect_stdout(self.output):
            code = cli.main(["install", "--system"])

        self.assertEqual(code, 1)
        self.assertIn("Run this with sudo: it writes to /etc/systemd/system.",
                      self.output.getvalue())
        install_system.assert_not_called()

    def test_cli_system_refuses_missing_root(self):
        self._write_config([self.root / "missing"])
        with patch.dict(os.environ, {"LAZY_CATALOG_CONFIG": str(self.config_path)}), \
                patch("lazycatalog.cli.os.geteuid", return_value=0), \
                patch("lazycatalog.install.install_system") as install_system, \
                redirect_stdout(self.output):
            code = cli.main(["install", "--system"])

        self.assertEqual(code, 1)
        self.assertIn("doesn't exist yet", self.output.getvalue())
        install_system.assert_not_called()

    def test_cli_system_uses_system_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "movies"
            second = Path(tmp) / "tv"
            first.mkdir()
            second.mkdir()
            self._write_config([first, second])
            clean_env = {key: value for key, value in os.environ.items()
                         if key != "LAZY_CATALOG_CONFIG"}
            with patch.dict(os.environ, clean_env, clear=True), \
                    patch("lazycatalog.install.SYSTEM_CONFIG", self.config_path), \
                    patch("lazycatalog.cli.os.geteuid", return_value=0), \
                    patch("lazycatalog.install.install_system",
                          return_value=(True, "drop-in")) as install_system, \
                    redirect_stdout(self.output):
                code = cli.main(["install", "--system"])

        self.assertEqual(code, 0)
        install_system.assert_called_once_with([first, second])
        self.assertIn("drop-in", self.output.getvalue())
        self.assertIn("Logs: journalctl -u lazy-catalog-update -u lazy-catalog-serve",
                      self.output.getvalue())


class UserInstallUnchangedTest(unittest.TestCase):
    def test_user_install_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}), \
                patch("lazycatalog.install._systemctl",
                      return_value=(0, "")) as systemctl:
            ok, _detail = install.install(
                [Path("/srv/media")], Path("/repo"), Path("/cfg.json"))

        self.assertTrue(ok)
        self.assertEqual([call.args[0] for call in systemctl.call_args_list],
                         [["daemon-reload"],
                          ["enable", "--now", *install.UNITS]])
        self.assertTrue(all(call.kwargs.get("user", True) is True
                            for call in systemctl.call_args_list))


if __name__ == "__main__":
    unittest.main()
