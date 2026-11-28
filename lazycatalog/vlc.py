"""Read VLC's playback history on macOS.

VLC writes this file when it quits, and removes an item once it has been
played nearly to the end, so absence does not mean unwatched.
"""

from __future__ import annotations

import plistlib
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

PREFS = Path.home() / "Library" / "Preferences" / "org.videolan.vlc.plist"


def _path(url: str) -> Optional[str]:
    """The local path VLC recorded, or None for anything but a file URL."""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme != "file":
        return None
    return unicodedata.normalize("NFC", unquote(parsed.path))


def history(prefs: Optional[Path] = None) -> Tuple[List[str], Dict[str, int]]:
    """Return (oldest-first paths, {path: stopped-at seconds})."""
    try:
        with (prefs or PREFS).open("rb") as fh:
            data = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError):
        return [], {}
    if not isinstance(data, dict):
        return [], {}

    paths: List[str] = []
    entries = data.get("recentlyPlayedMediaList")
    if isinstance(entries, list):
        for url in entries:
            path = _path(url)
            if path is not None:
                paths.append(path)

    positions: Dict[str, int] = {}
    recorded = data.get("recentlyPlayedMedia")
    if isinstance(recorded, dict):
        for url, seconds in recorded.items():
            path = _path(url)
            if path is None or isinstance(seconds, bool):
                continue
            if not isinstance(seconds, (int, float)):
                continue
            positions[path] = int(seconds)
    return paths, positions
