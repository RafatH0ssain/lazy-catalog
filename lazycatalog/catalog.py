"""Orchestration: scan the library, settle new folders, enrich, render.

The order matters. Watched state is read back from CONTENTS.md *before*
anything is written, and the file is only rewritten from the cache, so a run
that dies halfway leaves the previous file intact.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import config, probe, render_md, scan, trash
from .cache import Cache, new_record

CONTENTS_NAME = "CONTENTS.md"
LOCK_NAME = "run.lock"

# Bumped whenever enrichment starts collecting something it didn't before, so
# titles catalogued under an older version are revisited once. Without this a
# new field can never reach existing records: the first version to want an
# IMDb id had no way to fetch one for titles that were already "enriched".
ENRICH_VERSION = 2
CACHE_NAME = "cache.json"
WEB_NAME = "index.html"

# How patiently a newly seen folder is watched before it is published. A
# torrent creates its folder long before the file is finished, so a folder is
# only catalogued once its size stops changing between checks.
SETTLE_ROUNDS = 4
SETTLE_SECONDS = 30

Reporter = Callable[[str], None]


def _noop(_message: str) -> None:
    pass


def _tech_signature(entry: scan.Entry) -> str:
    """Identifies the file the tech specs were read from."""
    if not entry.videos:
        return ""
    largest = max(entry.videos, key=lambda v: v.size)
    return "{}:{}".format(largest.path.name, largest.size)


def _apply_local_facts(record: Dict[str, Any], entry: scan.Entry) -> None:
    """Copy across everything the filesystem knows. Always authoritative.

    This runs on every pass, not just at first sight, because the disk can
    change under a title that is already catalogued — a better rip replaces a
    worse one, subtitles get downloaded, a season is added.
    """
    record["kind"] = entry.kind
    record["root"] = str(entry.path.parent)
    # Until TMDB has confirmed a title, it is only this parser's reading of the
    # folder name — so keep it in step with the parser. Once enriched, TMDB's
    # name is authoritative and is left alone.
    if not record.get("enriched"):
        record["title"] = entry.parsed.title
        record["year"] = entry.parsed.year
    record["total_size"] = entry.total_size
    record["episode_count"] = entry.episode_count
    record["specials"] = entry.specials
    record["seasons"] = {str(k): v for k, v in sorted(entry.seasons.items())}
    record["external_subs"] = entry.external_subs
    record["issues"] = list(entry.issues)

    # Stored relative to the title's root so the cache stays portable.
    primary = entry.primary_video()
    if primary is not None:
        try:
            record["video"] = str(primary.path.relative_to(entry.path.parent))
        except ValueError:
            record["video"] = None
    else:
        record["video"] = None

    # ffprobe is cheap but not free, so only re-read when the file it described
    # has actually changed — or when the stored reading predates a fix to how
    # it was interpreted.
    signature = _tech_signature(entry)
    if signature and (signature != record.get("tech_sig")
                      or record.get("tech_version") != probe.VERSION):
        tech = probe.describe(entry)
        if tech:
            record["tech"] = tech
            record["tech_sig"] = signature
            record["tech_version"] = probe.VERSION


def update(
    cfg: Dict[str, Any],
    settle_rounds: int = SETTLE_ROUNDS,
    settle_seconds: int = SETTLE_SECONDS,
    enrich: Optional[Callable[[Dict[str, Any], scan.Entry], None]] = None,
    report: Reporter = _noop,
    now: Optional[datetime] = None,
    force_ready: bool = False,
) -> Dict[str, Any]:
    """Bring the cache and CONTENTS.md in line with what's on disk."""
    catalog_dir = config.catalog_dir(cfg)
    state = config.state_dir(cfg)
    cache_path = state / CACHE_NAME

    # An existing library seen for the first time isn't a pile of in-progress
    # downloads, so import it immediately instead of making the user sit
    # through a settle cycle for files that finished months ago.
    if not cache_path.is_file():
        force_ready = True

    cache = Cache.load(cache_path)

    entries: List[scan.Entry] = []
    first_seen_at: Dict[str, Path] = {}
    for root in config.library_roots(cfg):
        for entry in scan.scan_library(root):
            if entry.key in first_seen_at:
                report("duplicate: {} in {} is already catalogued from {}; "
                       "skipped".format(entry.key, root, first_seen_at[entry.key]))
                continue
            first_seen_at[entry.key] = root
            entries.append(entry)
    by_key = {e.key: e for e in entries}

    # Ticked boxes are a human input; read them before the file is replaced.
    contents = catalog_dir / CONTENTS_NAME
    if contents.is_file():
        watched = render_md.read_watched(contents.read_text(encoding="utf-8"))
        for key, is_watched in watched.items():
            record = cache.get(key)
            if record:
                record["watched"] = is_watched

    removed = cache.sync_keys(list(by_key))
    for key in removed:
        report("removed: {}".format(key))

    added: List[str] = []
    for entry in entries:
        record = cache.get(entry.key)
        if record is None:
            record = new_record(
                entry.key, entry.parsed.title, entry.parsed.year, entry.kind)
            cache.put(record)
            added.append(entry.key)
            report("new: {}".format(entry.key))
        _apply_local_facts(record, entry)

    # Settle pass: a folder whose signature is unchanged since last look is done
    # being written and can be published.
    pending = _settle(
        cache, by_key, settle_rounds, settle_seconds, report, force_ready)

    if enrich:
        for record in cache.ready():
            if not _needs_enrichment(record):
                continue
            entry = by_key.get(record["key"])
            if entry is not None:
                enrich(record, entry)
                # Stamped here rather than inside the callback so the rule
                # holds for every enricher, including the ones in tests.
                record["enrich_version"] = ENRICH_VERSION

    cache.save()

    ready = cache.ready()
    catalog_dir.mkdir(parents=True, exist_ok=True)
    contents.write_text(render_md.render(ready, now=now), encoding="utf-8")
    web = write_web(cfg, ready, now=now)

    return {
        "added": added,
        "removed": removed,
        "pending": pending,
        "total": len(ready),
        "contents": contents,
        "web": web,
    }


def _needs_enrichment(record: Dict[str, Any]) -> bool:
    """Whether this record still has something to fetch.

    A title is done when it was enriched by the current version. Anything
    older is revisited once, so a field added later reaches the whole library
    without a rebuild that would throw away watched state and mood tags.
    """
    if not record.get("enriched"):
        return True
    return int(record.get("enrich_version") or 1) < ENRICH_VERSION


def _settle(
    cache: Cache,
    by_key: Dict[str, scan.Entry],
    rounds: int,
    seconds: int,
    report: Reporter,
    force_ready: bool = False,
) -> List[str]:
    """Promote pending records whose folders have stopped changing."""
    def sweep() -> List[str]:
        still: List[str] = []
        for record in cache:
            if record.get("status") == "ready":
                continue
            entry = by_key.get(record["key"])
            if entry is None:
                continue
            signature = scan.folder_signature(entry.path)
            if force_ready and not entry.incomplete:
                record["signature"] = signature
                record["status"] = "ready"
                continue
            if entry.incomplete:
                record["signature"] = signature
                still.append(record["key"])
                continue
            if signature and signature == record.get("signature"):
                # The facts were read before the wait, when files may still
                # have been arriving.
                _apply_local_facts(record, entry)
                record["status"] = "ready"
                report("settled: {}".format(record["key"]))
            else:
                record["signature"] = signature
                still.append(record["key"])
        return still

    pending = sweep()
    attempts = 0
    while pending and attempts < rounds:
        time.sleep(seconds)
        attempts += 1
        report("waiting on {} folder(s) to finish downloading".format(len(pending)))
        for key in list(pending):
            entry = by_key.get(key)
            if entry is not None:
                # Re-scan so a folder that just gained its final file is seen.
                by_key[key] = scan.scan_folder(entry.path)
        pending = sweep()

    return pending


def title_path(cfg: Dict[str, Any], record: Dict[str, Any]) -> Optional[Path]:
    """Where a catalogued title actually lives, or None if it isn't on disk.

    A cached root is only trusted when it is one of the configured roots: a
    stale or hand-edited cache must never point outside them. A record from an
    older cache has no root, so find the title in the first root that has it.
    A server root reached over a mounted share has a different path but the
    same folder name here; when exactly one configured root has that name, the
    title is looked up there. The result is always inside a configured root.
    """
    roots = config.library_roots(cfg)
    key = record["key"]
    stored = record.get("root")
    if stored:
        wanted = Path(str(stored)).expanduser().resolve()
        for root in roots:
            if root.resolve() == wanted:
                return root / key
        named = [root for root in roots if root.name == Path(str(stored)).name]
        if len(named) == 1:
            return named[0] / key
        return None
    for root in roots:
        candidate = root / key
        if candidate.exists():
            return candidate
    return None


def delete_by_key(cfg: Dict[str, Any], key: str, trasher=trash.move
                  ) -> Tuple[bool, str]:
    """Move one catalogued title to the trash. Returns (done, message).

    Takes the cache key rather than a path, and proves the path it resolves to
    is inside the title's root before anything moves — the caller may be a web
    request, and a stale or hand-edited cache must not be able to point this
    somewhere else.
    """
    from .cache import Cache

    cache = Cache.load(config.state_dir(cfg) / CACHE_NAME)
    record = cache.get(key)
    if record is None:
        return False, "That title isn't in the catalogue."

    target = title_path(cfg, record)
    if target is None:
        return False, "That title isn't on disk any more."

    ok, why = trash.check(target, target.parent)
    if not ok:
        return False, why

    trash_dir = config.trash_dir(cfg)
    moved, message = trasher(target, trash_dir)
    if not moved:
        # The catalogue should keep describing what is actually on disk.
        return False, "Could not move it: {}".format(message)

    label = record.get("title") or key
    if record.get("year"):
        label += " ({})".format(record["year"])

    cache.remove(key)
    cache.save()
    ready = cache.ready()
    (config.catalog_dir(cfg) / CONTENTS_NAME).write_text(
        render_md.render(ready), encoding="utf-8")
    write_web(cfg, ready)
    return True, "Moved {} to {}".format(label, trash_dir)


def set_watched(cfg: Dict[str, Any], key: str, watched: bool
                ) -> Tuple[bool, str]:
    """Change one title's watched state from the page. Returns (done, message).

    CONTENTS.md is a human input too, so its ticks are read back into the cache
    before anything is written — a box ticked by hand must not be overwritten
    by this write.
    """
    cache = Cache.load(config.state_dir(cfg) / CACHE_NAME)
    record = cache.get(key)
    if record is None:
        return False, "That title isn't in the catalogue."

    contents = config.catalog_dir(cfg) / CONTENTS_NAME
    if contents.is_file():
        ticks = render_md.read_watched(contents.read_text(encoding="utf-8"))
        for tick_key, is_watched in ticks.items():
            tick_record = cache.get(tick_key)
            if tick_record:
                tick_record["watched"] = is_watched

    record["watched"] = bool(watched)
    cache.save()

    ready = cache.ready()
    contents.parent.mkdir(parents=True, exist_ok=True)
    contents.write_text(render_md.render(ready), encoding="utf-8")
    write_web(cfg, ready)

    label = record.get("title") or key
    if record.get("year"):
        label += " ({})".format(record["year"])
    return True, "Marked {} as {}".format(label, "seen" if watched else "not seen")


def rebuild(cfg: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    """Throw the cache away and start over, keeping watched state."""
    state = config.state_dir(cfg)
    cache_path = state / CACHE_NAME
    contents = config.catalog_dir(cfg) / CONTENTS_NAME

    watched: Dict[str, bool] = {}
    if contents.is_file():
        watched = render_md.read_watched(contents.read_text(encoding="utf-8"))

    if cache_path.is_file():
        cache_path.unlink()

    # Nothing has a recorded signature now, so publish immediately rather than
    # making the user wait out a settle cycle for files that are already there.
    kwargs.setdefault("settle_rounds", 0)
    kwargs.setdefault("force_ready", True)
    result = update(cfg, **kwargs)

    if watched:
        cache = Cache.load(cache_path)
        for key, is_watched in watched.items():
            record = cache.get(key)
            if record:
                record["watched"] = is_watched
        cache.save()
        ready = cache.ready()
        contents.write_text(
            render_md.render(ready, now=kwargs.get("now")), encoding="utf-8")
        write_web(cfg, ready, now=kwargs.get("now"))
    return result


def write_web(cfg: Dict[str, Any], records, now: Optional[datetime] = None) -> Path:
    """Render the browsable page next to the cache, posters and all."""
    from . import render_web

    target = config.state_dir(cfg) / WEB_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_web.render(
        records, now=now,
        jellyfin_url=cfg.get("jellyfin_url") or ""), encoding="utf-8")
    return target
