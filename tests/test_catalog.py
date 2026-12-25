import tempfile
import unittest
from unittest import mock
from pathlib import Path

from lazycatalog import catalog, config, render_md, trash
from lazycatalog.cache import Cache


def make(root: Path, rel: str, size: int = 1024) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    return path


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "TV"
        self.root.mkdir()
        self.cfg = dict(config.DEFAULTS, library_path=str(self.root))
        make(self.root, "Her (2013) [1080p]/Her.mp4")
        make(self.root, "Dogma (1999)/Dogma.mkv")

    def tearDown(self):
        self.tmp.cleanup()

    def run_update(self, **kw):
        kw.setdefault("settle_rounds", 0)
        return catalog.update(self.cfg, **kw)

    def contents(self) -> str:
        return (self.root / catalog.CONTENTS_NAME).read_text(encoding="utf-8")

    def cache(self) -> Cache:
        return Cache.load(config.state_dir(self.cfg) / catalog.CACHE_NAME)

    def cache_save(self, record) -> None:
        cache = self.cache()
        cache.put(record)
        cache.save()

    # -- first import --------------------------------------------------

    def test_first_run_publishes_immediately(self):
        result = self.run_update()
        self.assertEqual(result["total"], 2)
        self.assertIn("**Her** (2013)", self.contents())
        self.assertIn("**Dogma** (1999)", self.contents())

    def test_state_lives_beside_the_library_not_inside_the_listing(self):
        self.run_update()
        self.assertTrue((self.root / ".lazy" / "cache.json").is_file())
        self.assertNotIn(".lazy", self.contents())

    # -- settling ------------------------------------------------------

    def test_a_folder_added_later_waits_one_pass_before_publishing(self):
        self.run_update()
        make(self.root, "Closer (2004)/Closer.mkv")

        first = self.run_update()
        self.assertIn("Closer (2004)", first["pending"])
        self.assertNotIn("**Closer**", self.contents())

        second = self.run_update()
        self.assertEqual(second["pending"], [])
        self.assertIn("**Closer**", self.contents())

    def test_a_growing_download_stays_pending(self):
        self.run_update()
        make(self.root, "Growing (2021)/film.mkv", 100)
        self.run_update()
        make(self.root, "Growing (2021)/film.mkv", 900)   # still downloading
        result = self.run_update()
        self.assertIn("Growing (2021)", result["pending"])

    def test_incomplete_marker_blocks_publication_even_when_size_is_stable(self):
        self.run_update()
        make(self.root, "Torrenting (2022)/film.mkv.part", 100)
        self.run_update()
        result = self.run_update()
        self.assertIn("Torrenting (2022)", result["pending"])

    def test_now_publishes_without_waiting(self):
        self.run_update()
        make(self.root, "Closer (2004)/Closer.mkv")
        result = self.run_update(force_ready=True)
        self.assertEqual(result["pending"], [])
        self.assertIn("**Closer**", self.contents())

    # -- deletion and watched state -----------------------------------

    def test_deleting_a_folder_removes_it_from_the_file(self):
        self.run_update()
        for child in (self.root / "Dogma (1999)").iterdir():
            child.unlink()
        (self.root / "Dogma (1999)").rmdir()
        result = self.run_update()
        self.assertEqual(result["removed"], ["Dogma (1999)"])
        self.assertNotIn("**Dogma**", self.contents())

    def test_ticking_a_box_survives_the_next_run(self):
        self.run_update()
        text = self.contents().replace(
            "- [ ] **Her**", "- [x] **Her**")
        (self.root / catalog.CONTENTS_NAME).write_text(text, encoding="utf-8")

        self.run_update()
        state = render_md.read_watched(self.contents())
        self.assertTrue(state["Her (2013) [1080p]"])
        self.assertFalse(state["Dogma (1999)"])

    def test_rebuild_keeps_watched_state(self):
        self.run_update()
        text = self.contents().replace("- [ ] **Her**", "- [x] **Her**")
        (self.root / catalog.CONTENTS_NAME).write_text(text, encoding="utf-8")

        catalog.rebuild(self.cfg)
        self.assertTrue(render_md.read_watched(self.contents())["Her (2013) [1080p]"])

    # -- enrichment ----------------------------------------------------

    def test_enrich_runs_once_per_title_and_not_again(self):
        seen = []

        def enrich(record, entry):
            seen.append(record["key"])
            record["enriched"] = True

        self.run_update(enrich=enrich)
        self.assertEqual(sorted(seen), ["Dogma (1999)", "Her (2013) [1080p]"])

        seen.clear()
        self.run_update(enrich=enrich)
        self.assertEqual(seen, [])

    def test_pending_titles_are_not_enriched(self):
        self.run_update()
        make(self.root, "Closer (2004)/Closer.mkv")
        seen = []
        self.run_update(enrich=lambda r, e: seen.append(r["key"]))
        self.assertNotIn("Closer (2004)", seen)

    def test_episodes_that_arrive_while_settling_are_counted(self):
        self.run_update()
        make(self.root, "Show (2013) Season 3/Show - S03E01.mkv")

        def finish_copying(_seconds):
            make(self.root, "Show (2013) Season 3/Show - S03E02.mkv")

        with mock.patch.object(catalog.time, "sleep", finish_copying):
            self.run_update(settle_rounds=2)
        record = self.cache().get("Show (2013) Season 3")
        self.assertEqual(record["status"], "ready")
        self.assertEqual(record["episode_count"], 2)
        self.assertEqual(record["seasons"], {"3": 2})
        self.assertEqual(record["total_size"], 2048)

    def test_local_facts_refresh_even_for_settled_titles(self):
        self.run_update()
        make(self.root, "Her (2013) [1080p]/Her.mp4", 5000)
        self.run_update()
        self.assertEqual(self.cache().get("Her (2013) [1080p]")["total_size"], 5000)

    # -- loose files ---------------------------------------------------

    def test_a_loose_file_reaches_contents_md(self):
        make(self.root, "Coyote.vs.Acme.2026.1080p.HEVC.x265.RMTeam.mkv")
        self.run_update()
        self.assertIn("**Coyote vs Acme** (2026)", self.contents())

    def test_a_loose_file_records_a_playable_path(self):
        make(self.root, "Leviticus.2026.1080p.mkv")
        self.run_update()
        record = self.cache().get("Leviticus.2026.1080p.mkv")
        self.assertEqual(record["video"], "Leviticus.2026.1080p.mkv")

    def test_deleting_a_loose_file_removes_it(self):
        make(self.root, "Leviticus.2026.1080p.mkv")
        self.run_update()
        (self.root / "Leviticus.2026.1080p.mkv").unlink()
        result = self.run_update()
        self.assertEqual(result["removed"], ["Leviticus.2026.1080p.mkv"])

    def test_a_loose_file_still_being_written_stays_pending(self):
        self.run_update()
        make(self.root, "Leviticus.2026.1080p.mkv", 100)
        self.run_update()
        make(self.root, "Leviticus.2026.1080p.mkv", 900)   # still growing
        result = self.run_update()
        self.assertIn("Leviticus.2026.1080p.mkv", result["pending"])

    def test_a_finished_loose_file_publishes_on_the_next_pass(self):
        self.run_update()
        make(self.root, "Leviticus.2026.1080p.mkv", 500)
        self.run_update()
        result = self.run_update()
        self.assertEqual(result["pending"], [])
        self.assertIn("**Leviticus**", self.contents())

    def test_a_parser_improvement_reaches_titles_that_never_matched(self):
        """An unenriched title is only ever our own guess, so it should track
        the parser rather than keep a guess made by an older version."""
        make(self.root, "Show Season 1 720p BluRay- mRs/ep.mkv")
        self.run_update()
        record = self.cache().get("Show Season 1 720p BluRay- mRs")
        record["title"] = "Show Season 1"          # what an older parser stored
        self.cache_save(record)

        self.run_update()
        self.assertEqual(self.cache().get("Show Season 1 720p BluRay- mRs")["title"],
                         "Show")

    def test_a_title_confirmed_by_tmdb_is_left_alone(self):
        """TMDB's name is better than ours; don't overwrite it with a guess."""
        make(self.root, "Show Season 1 720p BluRay- mRs/ep.mkv")
        self.run_update()
        record = self.cache().get("Show Season 1 720p BluRay- mRs")
        record.update(title="Game of Thrones", enriched=True)
        self.cache_save(record)

        self.run_update()
        self.assertEqual(self.cache().get("Show Season 1 720p BluRay- mRs")["title"],
                         "Game of Thrones")

    def test_missing_library_raises(self):
        cfg = dict(self.cfg, library_path=str(self.root / "nope"))
        with self.assertRaises(FileNotFoundError):
            catalog.update(cfg, settle_rounds=0)


if __name__ == "__main__":
    unittest.main()


class MultiRootTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.movies = base / "movies"
        self.tv = base / "tv"
        self.catalog_dir = base / "catalog"
        self.trash_dir = base / "trash"
        self.movies.mkdir()
        self.tv.mkdir()
        make(self.movies, "Her (2013)/Her.mp4")
        make(self.tv, "Hannibal/Season 01/Hannibal.S01E01.mkv")
        self.cfg = dict(config.DEFAULTS,
                        library_paths=[self.movies, self.tv],
                        catalog_path=self.catalog_dir)
        self.report = []
        catalog.update(self.cfg, settle_rounds=0, force_ready=True,
                       report=self.report.append)

    def tearDown(self):
        self.tmp.cleanup()

    def cache(self, cfg=None):
        return Cache.load(config.state_dir(cfg or self.cfg) / catalog.CACHE_NAME)

    def test_both_roots_are_catalogued_with_their_own_root(self):
        cache = self.cache()
        self.assertIsNotNone(cache.get("Her (2013)"))
        self.assertIsNotNone(cache.get("Hannibal"))
        self.assertEqual(cache.get("Her (2013)")["root"], str(self.movies))
        self.assertEqual(cache.get("Hannibal")["root"], str(self.tv))

    def test_the_catalog_lives_in_its_own_folder(self):
        self.assertTrue((self.catalog_dir / catalog.CONTENTS_NAME).is_file())
        self.assertFalse((self.movies / catalog.CONTENTS_NAME).exists())
        self.assertFalse((self.tv / catalog.CONTENTS_NAME).exists())
        self.assertTrue((self.catalog_dir / ".lazy" / "cache.json").is_file())

    def test_a_duplicate_key_is_skipped_and_reported(self):
        make(self.tv, "Her (2013)/Her.mp4")
        lines = []
        catalog.update(self.cfg, settle_rounds=0, force_ready=True,
                       report=lines.append)
        duplicates = [line for line in lines if line.startswith("duplicate:")]
        self.assertTrue(duplicates)
        self.assertIn("Her (2013)", duplicates[0])
        self.assertIn(str(self.movies), duplicates[0])
        self.assertEqual(self.cache().get("Her (2013)")["root"], str(self.movies))

    def test_title_path_refuses_a_root_that_is_not_configured(self):
        record = self.cache().get("Hannibal")
        self.assertEqual(catalog.title_path(self.cfg, record), self.tv / "Hannibal")
        stranger = dict(record, root=str(Path(self.tmp.name) / "elsewhere"))
        self.assertIsNone(catalog.title_path(self.cfg, stranger))

    def test_title_path_falls_back_to_the_root_with_the_same_name(self):
        record = {"key": "Her (2013)", "root": "/srv/media/movies"}
        self.assertEqual(catalog.title_path(self.cfg, record),
                         self.movies / "Her (2013)")

    def test_title_path_needs_exactly_one_root_with_that_name(self):
        other = Path(self.tmp.name) / "elsewhere" / "movies"
        other.mkdir(parents=True)
        cfg = dict(self.cfg, library_paths=[self.movies, self.tv, other])
        record = {"key": "Her (2013)", "root": "/srv/media/movies"}
        self.assertIsNone(catalog.title_path(cfg, record))

    def test_title_path_with_a_root_name_matching_nothing_is_refused(self):
        record = {"key": "Her (2013)", "root": "/srv/media/unknown"}
        self.assertIsNone(catalog.title_path(self.cfg, record))

    def test_delete_moves_the_title_from_its_root_to_the_trash(self):
        cfg = dict(self.cfg, trash_path=str(self.trash_dir))
        ok, message = catalog.delete_by_key(cfg, "Hannibal", trasher=trash.move)
        self.assertTrue(ok)
        self.assertIn(str(self.trash_dir), message)
        self.assertFalse((self.tv / "Hannibal").exists())
        self.assertTrue((self.trash_dir / "Hannibal" / "Season 01"
                         / "Hannibal.S01E01.mkv").is_file())
        self.assertIsNone(self.cache(cfg).get("Hannibal"))


class BackfillTest(unittest.TestCase):
    """New fields must reach titles catalogued before those fields existed."""

    def test_a_record_from_an_older_version_is_revisited(self):
        record = {"enriched": True, "enrich_version": catalog.ENRICH_VERSION - 1}
        self.assertTrue(catalog._needs_enrichment(record))

    def test_a_record_predating_versioning_is_revisited(self):
        """This is the real case: every title enriched before imdb_id existed."""
        record = {"enriched": True, "imdb_id": None, "ratings": {}}
        self.assertTrue(catalog._needs_enrichment(record))

    def test_a_current_record_is_left_alone(self):
        record = {"enriched": True, "enrich_version": catalog.ENRICH_VERSION}
        self.assertFalse(catalog._needs_enrichment(record))

    def test_an_unenriched_title_always_needs_work(self):
        self.assertTrue(catalog._needs_enrichment({"enriched": False}))

    def test_a_film_omdb_has_no_scores_for_is_not_retried_every_run(self):
        """Absent scores are a fact about the film, not a reason to keep asking."""
        record = {"enriched": True, "enrich_version": catalog.ENRICH_VERSION,
                  "imdb_id": "tt1", "ratings": {}}
        self.assertFalse(catalog._needs_enrichment(record))
