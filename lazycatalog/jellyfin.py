"""Resolve catalogue titles to Jellyfin links.

The browser can only reach Jellyfin's web address, but matching a title to its
detail page needs the API. The server does that lookup once and embeds a plain
URL in each payload, so the page itself never needs an API key.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Set

TIMEOUT = 10


def item_ids(base_url: str, api_key: str, root_names: Set[str], opener=None
             ) -> Dict[str, str]:
    """Map each library key to its Jellyfin item id, first match per key wins.

    A Jellyfin Path mirrors the on-disk layout, so the folder right after the
    library root is the same key the catalogue uses — a folder name, or the
    filename of a loose video.
    """
    if not base_url or not api_key:
        return {}
    opener = opener or urllib.request.urlopen
    url = "{}/Items?Recursive=true&IncludeItemTypes=Movie,Series&Fields=Path".format(
        base_url.rstrip('/'))
    request = urllib.request.Request(url, headers={"X-Emby-Token": api_key})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
        items = payload["Items"]
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return {}

    ids: Dict[str, str] = {}
    for item in items:
        item_id = item.get("Id")
        path = item.get("Path")
        if not item_id or not path:
            continue
        parts = str(path).split("/")
        for index, part in enumerate(parts[:-1]):
            if part in root_names:
                key = parts[index + 1]
                if key and key not in ids:
                    ids[key] = str(item_id)
                break
    return ids


def link(base_url: str, record: Dict[str, Any], ids: Dict[str, str]) -> str:
    """A Jellyfin URL for one record: its detail page, else a title search."""
    if not base_url:
        return ""
    base = base_url.rstrip('/')
    item_id = ids.get(record["key"])
    if item_id:
        return "{}/web/#/details?id={}".format(base, item_id)
    title = record.get("title") or record["key"]
    return "{}/web/#/search?query={}".format(base, urllib.parse.quote(title))
