import argparse
import tempfile
import unittest
from pathlib import Path

from lazycatalog import cli, config


class ClientModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_remote_url_returns_one_without_creating_state(self):
        cfg = dict(config.DEFAULTS,
                   library_path=str(self.root),
                   remote_url="http://example.invalid:8770")
        args = argparse.Namespace(quiet=True, no_enrich=True, no_llm=True, now=True)

        result = cli._run(cfg, args, rebuild=False)

        self.assertEqual(result, 1)
        self.assertFalse((self.root / ".lazy").exists())


if __name__ == "__main__":
    unittest.main()
