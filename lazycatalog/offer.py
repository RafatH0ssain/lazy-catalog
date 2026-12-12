"""Ask about missing subtitles from a native macOS dialog.

The state file lives beside the config rather than in the library's `.lazy`
folder: the library can be a mounted share, and a job that runs on this Mac must
never write there. One dialog per title, and every answer is remembered so a
title is only ever asked about once (a "later" is retried the next day).
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import catalog, config, scan, subs
from .cache import Cache

STATE_NAME = "offers.json"
LOCK_NAME = "offers.lock"
LABEL = "com.lazy-catalog.offer"
LOG_NAME = "lazy-catalog-offer.log"
INTERVAL_SECONDS = 300
DIALOG_TIMEOUT = 660           # 600 seconds of patience, plus room to answer
MAX_FILES = 25

DIALOG_SCRIPT = """on run argv
    set theAnswer to display dialog (item 1 of argv) with title "lazy-catalog" buttons {"No", "Download"} default button "Download" giving up after 600
    return (button returned of theAnswer) & ":" & (gave up of theAnswer)
end run
"""

NOTIFY_SCRIPT = """on run argv
    display notification (item 1 of argv) with title "lazy-catalog"
end run
"""

Ask = Callable[[str, Sequence[str]], str]
Notify = Callable[[str], None]
Fetch = Callable[[Path, Sequence[str]], Tuple[bool, str]]


class StateError(Exception):
    """Raised when offers.json exists but can't be used. Never overwritten."""


class DialogError(Exception):
    """Raised when the dialog can't be shown. Nothing is recorded for the title."""


def state_path() -> Path:
    """The local state file, beside the config and never on the share."""
    return config.config_path().with_name(STATE_NAME)


def lock_path() -> Path:
    """A lock beside the state file, so two runs can't show the same dialog."""
    return state_path().with_name(LOCK_NAME)


def load_state() -> Dict[str, Any]:
    """Read offers.json, or return an empty state when it doesn't exist yet."""
    path = state_path()
    if not path.is_file():
        return {"titles": {}}
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError) as exc:
        raise StateError(
            "{} is unreadable ({}). It has been left untouched.".format(path, exc)
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("titles"), dict):
        raise StateError(
            "{} must contain a titles object. It has been left untouched.".format(path))
    return data


def save_state(state: Dict[str, Any]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write then rename, so a crash can't truncate a good state file.
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    os.replace(str(tmp), str(path))


def title_label(record: Dict[str, Any]) -> str:
    """'Title (Year)', with the year left off when it isn't known."""
    title = record.get("title") or record.get("key") or ""
    year = record.get("year")
    return "{} ({})".format(title, year) if year else title


def _language_names(languages: Sequence[str]) -> str:
    return "/".join("English" if code == "en" else code for code in languages)


def _today(value: Optional[date]) -> date:
    if value is None:
        return date.today()
    if isinstance(value, str):
        return date.fromisoformat(value)
    return value


def check(cfg: Dict[str, Any], ask: Ask, notify: Notify,
          fetch: Fetch = subs.fetch, today: Optional[date] = None) -> int:
    """Ask about titles with no subtitles. Returns how many dialogs were shown."""
    if not cfg.get("offer_subtitles"):
        return 0

    # An unmounted share has nothing to say, and recording anything for it
    # would make a title look handled when its disk wasn't even there.
    for root in config.library_roots(cfg):
        if not root.is_dir():
            return 0

    # The server owns this file, so only read it. A corrupt cache is not a
    # reason to guess, and never becomes a first run.
    cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME, readonly=True)
    ready = cache.ready()
    if not ready:
        return 0

    state = load_state()
    first_run = not state_path().is_file()
    titles = state["titles"]
    if first_run:
        for record in ready:
            titles[record["key"]] = {"status": "existing"}
        save_state(state)
        return 0

    current = _today(today)
    languages = cfg.get("subtitle_languages") or ["en"]
    dialogs = 0

    for record in sorted(ready, key=lambda r: (r.get("first_seen") or "",
                                                r.get("key") or "")):
        key = record["key"]
        seen = titles.get(key)
        if seen is not None:
            if seen.get("status") != "later":
                continue
            if current.isoformat() < (seen.get("retry_on") or ""):
                continue

        # A record with no tech has not been probed yet; asking now would be a
        # guess about the very file that decides whether subtitles are needed.
        if not record.get("tech"):
            continue

        if not subs.needs_subtitles(record):
            titles[key] = {"status": "has_subs"}
            save_state(state)
            continue

        path = catalog.title_path(cfg, record)
        if path is None or not path.exists():
            continue

        entry = scan.scan_folder(path)
        if entry.incomplete or not entry.videos:
            continue
        # The cache can be stale, so trust the disk's sidecar over it.
        if entry.external_subs:
            titles[key] = {"status": "has_subs"}
            save_state(state)
            continue

        label = title_label(record)
        answer = ask(label, languages)
        dialogs += 1

        if answer == "no":
            titles[key] = {"status": "declined"}
            save_state(state)
            continue
        if answer == "later":
            titles[key] = {
                "status": "later",
                "retry_on": (current + timedelta(days=1)).isoformat(),
            }
            save_state(state)
            continue
        if answer != "yes":
            raise DialogError("unexpected dialog answer: {!r}".format(answer))

        # Recorded before fetching: a crash must not turn into a retry loop
        # that burns the free providers' daily quota.
        titles[key] = {"status": "not_found"}
        save_state(state)

        videos = entry.videos[:MAX_FILES]
        found = 0
        last = ""
        for video in videos:
            ok, detail = fetch(video.path, languages)
            found += 1 if ok else 0
            last = detail

        if found:
            titles[key] = {"status": "downloaded"}
            save_state(state)

        if not found:
            notify("No subtitles downloaded for {}: {}".format(
                label, last or "nothing found"))
        elif len(videos) == 1:
            notify("Subtitles ready for {}.".format(label))
        else:
            notify("{} of {} subtitles found for {}.".format(
                found, len(videos), label))

    return dialogs


def ask_dialog(label: str, languages: Sequence[str]) -> str:
    """Show the native dialog. Titles travel as argv, never inside the script."""
    prompt = "{} has no subtitles.\nDownload {} subtitles?".format(
        label, _language_names(languages))
    try:
        done = subprocess.run(
            ["osascript", "-e", DIALOG_SCRIPT, "--", prompt],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=DIALOG_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise DialogError("the subtitle dialog timed out") from exc
    except OSError as exc:
        raise DialogError("could not show the subtitle dialog: {}".format(exc)) from exc

    if done.returncode != 0:
        detail = (done.stderr.decode("utf-8", "replace").strip()
                  or done.stdout.decode("utf-8", "replace").strip())
        raise DialogError(detail or "osascript failed")

    text = done.stdout.decode("utf-8", "replace").strip()
    if text.lower().endswith(":true"):
        return "later"
    if text.startswith("No:"):
        return "no"
    if text.startswith("Download:"):
        return "yes"
    raise DialogError("unexpected dialog output: {!r}".format(text))


def notify_mac(message: str) -> None:
    """One notification. A missing dial helper must never break the run."""
    try:
        subprocess.run(
            ["osascript", "-e", NOTIFY_SCRIPT, "--", message],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


# -- LaunchAgent --------------------------------------------------------

def launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def plist_path() -> Path:
    return launch_agents_dir() / "{}.plist".format(LABEL)


def log_path() -> Path:
    return Path.home() / "Library" / "Logs" / LOG_NAME


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _path_env() -> str:
    parts: List[str] = []
    found = shutil.which("subliminal")
    if found:
        parts.append(str(Path(found).parent))
    parts.extend(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    return ":".join(parts)


def build_plist() -> Dict[str, Any]:
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "lazycatalog", "offer"],
        "WorkingDirectory": str(_repo_root()),
        "EnvironmentVariables": {
            "LAZY_CATALOG_CONFIG": str(config.config_path()),
            "PATH": _path_env(),
        },
        "RunAtLoad": True,
        "StartInterval": INTERVAL_SECONDS,
        "StandardErrorPath": str(log_path()),
    }


def _target() -> str:
    return "gui/{}/{}".format(os.getuid(), LABEL)


def install() -> Tuple[bool, str]:
    """Write the plist and (re)load it. Returns (ok, detail)."""
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path().parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        plistlib.dump(build_plist(), fh)

    # Ignoring failure here is deliberate: nothing loaded is the ordinary case.
    try:
        subprocess.run(["launchctl", "bootout", _target()],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        done = subprocess.run(
            ["launchctl", "bootstrap", "gui/{}".format(os.getuid()), str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)

    detail = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode != 0:
        return False, detail or "launchctl bootstrap failed"
    return True, str(path)


def uninstall() -> Tuple[bool, str]:
    """Stop the job and remove its plist."""
    try:
        subprocess.run(["launchctl", "bootout", _target()],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass

    path = plist_path()
    existed = path.is_file()
    try:
        path.unlink()
    except FileNotFoundError:
        return True, "nothing installed"
    except OSError as exc:
        return False, str(exc)
    return True, str(path) if existed else "nothing installed"
