import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lazycatalog import cli, config, scan
from lazycatalog.cache import new_record


def found(title: str, tmdb_id: int = 1) -> dict:
    return {"title": title, "tmdb_id": tmdb_id, "genres": [], "overview": ""}


class FakeTMDB:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def lookup(self, title, year, kind):
        self.calls.append((title, year, kind))
        answer = self.answers.get(title.lower())
        return dict(answer) if answer else None


class EnricherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = dict(config.DEFAULTS,
                        library_path=str(self.root),
                        tmdb_api_key="0123456789abcdef0123456789abcdef")
        self.messages = []

    def tearDown(self):
        self.tmp.cleanup()

    def make_entry(self, name, video="episode.S01E01.mkv"):
        folder = self.root / name
        folder.mkdir()
        (folder / video).write_bytes(b"0")
        return scan.scan_folder(folder)

    def enrich(self, entry, client, clean_name):
        with patch("lazycatalog.cli.tmdb.Client", return_value=client), \
                patch("lazycatalog.cli.llm.clean_name", clean_name), \
                patch("lazycatalog.cli.llm.mood_tags", return_value=[]):
            enrich = cli._enricher(self.cfg, self.messages.append)
            record = new_record(entry.key, entry.parsed.title,
                                entry.parsed.year, entry.kind)
            enrich(record, entry)
        return record

    def test_tmdb_finds_parser_title_so_the_model_is_never_asked(self):
        client = FakeTMDB({"it welcome to derry": found("IT Welcome to Derry")})
        clean = Mock(return_value=("IT", None))
        entry = self.make_entry("IT Welcome to Derry")

        self.assertEqual(entry.parsed.confidence, "low")
        record = self.enrich(entry, client, clean)

        clean.assert_not_called()
        self.assertEqual(record["title"], "IT Welcome to Derry")
        self.assertTrue(record["enriched"])
        self.assertEqual(client.calls, [("IT Welcome to Derry", None, "series")])
        self.assertFalse(any("named by model" in m for m in self.messages))

    def test_model_guess_is_used_after_tmdb_misses(self):
        client = FakeTMDB({"real title": found("Real Title")})
        clean = Mock(return_value=("Real Title", 2025))
        entry = self.make_entry("Mangled Folder Name")

        record = self.enrich(entry, client, clean)

        clean.assert_called_once_with(self.cfg["ollama_host"],
                                      self.cfg["ollama_model"], entry.key)
        self.assertEqual(client.calls, [("Mangled Folder Name", None, "series"),
                                        ("Real Title", 2025, "series")])
        self.assertEqual(record["title"], "Real Title")
        self.assertEqual(record["year"], 2025)
        self.assertEqual(record["tmdb_id"], 1)
        self.assertTrue(record["enriched"])
        self.assertIn("  named by model: Mangled Folder Name -> Real Title",
                      self.messages)

    def test_neither_lookup_finds_anything(self):
        client = FakeTMDB({})
        clean = Mock(return_value=("Another Guess", None))
        entry = self.make_entry("Mysterious Show Name")

        record = self.enrich(entry, client, clean)

        clean.assert_called_once()
        self.assertEqual(client.calls[-1], ("Another Guess", None, "series"))
        self.assertIn("no TMDB match", record["issues"])
        self.assertFalse(record["enriched"])
        self.assertTrue(any("no TMDB match for Another Guess" in m
                            for m in self.messages))


if __name__ == "__main__":
    unittest.main()
