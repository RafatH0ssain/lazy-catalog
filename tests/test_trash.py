import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lazycatalog import trash


class MoveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = Path(self.tmp.name) / "TV"
        self.library.mkdir()
        self.trash_dir = Path(self.tmp.name) / ".trash"

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_folder_is_moved_into_a_new_trash_dir_with_its_files(self):
        folder = self.library / "Her (2013)"
        (folder / "extras").mkdir(parents=True)
        (folder / "Her.mp4").write_bytes(b"video")
        self.assertFalse(self.trash_dir.exists())

        ok, message = trash.move(folder, self.trash_dir)

        self.assertTrue(ok)
        self.assertIn(str(self.trash_dir), message)
        self.assertFalse(folder.exists())
        self.assertTrue((self.trash_dir / "Her (2013)").is_dir())
        self.assertEqual((self.trash_dir / "Her (2013)" / "Her.mp4").read_bytes(),
                         b"video")

    def test_a_second_folder_with_the_same_name_becomes_name_2(self):
        first = self.library / "Name"
        first.mkdir()
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        second = other / "Name"
        second.mkdir()

        self.assertTrue(trash.move(first, self.trash_dir)[0])
        ok, _ = trash.move(second, self.trash_dir)

        self.assertTrue(ok)
        self.assertTrue((self.trash_dir / "Name").is_dir())
        self.assertTrue((self.trash_dir / "Name (2)").is_dir())
        self.assertFalse(second.exists())

    def test_a_file_collision_becomes_stem_2_suffix(self):
        source = self.library / "Her.mp4"
        source.write_bytes(b"new")
        self.trash_dir.mkdir(parents=True)
        (self.trash_dir / "Her.mp4").write_bytes(b"old")

        ok, _ = trash.move(source, self.trash_dir)

        self.assertTrue(ok)
        self.assertFalse(source.exists())
        self.assertEqual((self.trash_dir / "Her.mp4").read_bytes(), b"old")
        self.assertEqual((self.trash_dir / "Her (2).mp4").read_bytes(), b"new")

    def test_a_different_disk_is_refused_and_nothing_moves(self):
        folder = self.library / "Her"
        folder.mkdir()

        def device(path):
            return 1 if Path(path) == folder else 2

        with patch("lazycatalog.trash._device", side_effect=device):
            ok, message = trash.move(folder, self.trash_dir)

        self.assertFalse(ok)
        self.assertIn("different disk", message)
        self.assertTrue(folder.exists())
        self.assertFalse((self.trash_dir / "Her").exists())

    def test_a_failed_rename_leaves_the_source_in_place(self):
        folder = self.library / "Her"
        folder.mkdir()

        with patch("lazycatalog.trash.os.rename", side_effect=OSError("move failed")):
            ok, message = trash.move(folder, self.trash_dir)

        self.assertFalse(ok)
        self.assertIn("move failed", message)
        self.assertTrue(folder.exists())


if __name__ == "__main__":
    unittest.main()
