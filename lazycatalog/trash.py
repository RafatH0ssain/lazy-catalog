"""Move something into a trash folder on the same disk, never delete it.

A rename is instant and leaves the item intact, so a delete is undone by
moving the folder back. Nothing is ever unlinked.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Tuple


def check(path: Path, library: Path) -> Tuple[bool, str]:
    """Refuse anything that isn't a real item inside the library.

    The caller found this path through the cache, which can be stale or
    hand-edited, so it is proved rather than trusted before anything moves.
    """
    library = library.resolve()
    try:
        resolved = path.resolve()
    except OSError as exc:
        return False, str(exc)

    if resolved == library:
        return False, "That is the library folder itself."
    try:
        resolved.relative_to(library)
    except ValueError:
        return False, "That path is outside the library: {}".format(resolved)
    if not resolved.exists():
        return False, "That path does not exist any more: {}".format(resolved)
    return True, ""


def _device(path: Path) -> int:
    return os.stat(str(path)).st_dev


def move(path: Path, trash_dir: Path) -> Tuple[bool, str]:
    """Rename an item into the trash folder. Returns (moved, message)."""
    try:
        trash_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, str(exc)

    if _device(path) != _device(trash_dir):
        return False, ("{} is on a different disk from {}; refusing to copy "
                       "instead of moving".format(trash_dir, path))

    destination = trash_dir / path.name
    if destination.exists():
        if path.is_file():
            stem, suffix = path.stem, path.suffix
            number = 2
            while True:
                candidate = trash_dir / "{} ({}){}".format(stem, number, suffix)
                if not candidate.exists():
                    destination = candidate
                    break
                number += 1
        else:
            number = 2
            while True:
                candidate = trash_dir / "{} ({})".format(path.name, number)
                if not candidate.exists():
                    destination = candidate
                    break
                number += 1

    try:
        os.rename(path, destination)
    except OSError as exc:
        return False, str(exc)
    return True, "Moved to {}".format(destination)
