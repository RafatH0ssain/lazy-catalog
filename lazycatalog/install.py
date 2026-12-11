"""Generate and manage the systemd user units that keep the catalogue current.

PathChanged fires when a title folder appears in or disappears from a root. It
does not see changes deeper down, such as a new episode inside a show; the timer
is the backstop for those and for downloads still being written when the path
fired.

User units need lingering (``loginctl enable-linger``) to run without a login
session. Host and port for the page come from the config (``serve_host``,
``serve_port``), not from the unit.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

PREFIX = "lazy-catalog"
INTERVAL_MINUTES = 30

UPDATE_SERVICE = "{}-update.service".format(PREFIX)
UPDATE_PATH = "{}-update.path".format(PREFIX)
UPDATE_TIMER = "{}-update.timer".format(PREFIX)
SERVE_SERVICE = "{}-serve.service".format(PREFIX)

UNITS = (UPDATE_PATH, UPDATE_TIMER, SERVE_SERVICE)
FILES = (UPDATE_SERVICE,) + UNITS

SYSTEM_CONFIG = Path("/etc/lazy-catalog/config.json")
SYSTEM_DROPIN = Path(
    "/etc/systemd/system/lazy-catalog-update.path.d/roots.conf")


def unit_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "systemd" / "user"


def _render(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def build_units(roots: List[Path], repo: Path, config_path: Path,
                python: str) -> Dict[str, str]:
    update = _render(
        "[Unit]",
        "Description={}: refresh the catalogue".format(PREFIX),
        "",
        "[Service]",
        "Type=oneshot",
        "WorkingDirectory={}".format(repo),
        "Environment=LAZY_CATALOG_CONFIG={}".format(config_path),
        "Environment=PATH=/usr/local/bin:/usr/bin:/bin",
        "ExecStart={} -m lazycatalog update --quiet".format(python),
        "Nice=10",
        "IOSchedulingClass=idle",
    )

    path_lines = [
        "[Unit]",
        "Description={}: watch the library folders".format(PREFIX),
        "",
        "[Path]",
    ]
    path_lines.extend("PathChanged={}".format(root) for root in roots)
    path_lines.extend([
        "Unit={}".format(UPDATE_SERVICE),
        "",
        "[Install]",
        "WantedBy=default.target",
    ])

    timer = _render(
        "[Unit]",
        "Description={}: backstop refresh every {} minutes".format(
            PREFIX, INTERVAL_MINUTES),
        "",
        "[Timer]",
        "OnBootSec=5min",
        "OnUnitActiveSec={}min".format(INTERVAL_MINUTES),
        "Unit={}".format(UPDATE_SERVICE),
        "",
        "[Install]",
        "WantedBy=timers.target",
    )

    serve = _render(
        "[Unit]",
        "Description={}: library page".format(PREFIX),
        "After=network-online.target",
        "",
        "[Service]",
        "WorkingDirectory={}".format(repo),
        "Environment=LAZY_CATALOG_CONFIG={}".format(config_path),
        "ExecStart={} -m lazycatalog serve --no-open".format(python),
        "Restart=on-failure",
        "RestartSec=5",
        "",
        "[Install]",
        "WantedBy=default.target",
    )

    return {
        UPDATE_SERVICE: update,
        UPDATE_PATH: _render(*path_lines),
        UPDATE_TIMER: timer,
        SERVE_SERVICE: serve,
    }


def _systemctl(args: List[str], user: bool = True) -> Tuple[int, str]:
    command = ["systemctl"] + (["--user"] if user else []) + args
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def build_roots_dropin(roots: List[Path]) -> str:
    """Render the path-unit drop-in that adds each library root."""
    return _render("[Path]", *["PathChanged={}".format(root) for root in roots])


def install_system(roots: List[Path],
                   dropin: Path = SYSTEM_DROPIN) -> Tuple[bool, str]:
    """Write the roots drop-in and restart the packaged path unit."""
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text(build_roots_dropin(roots), encoding="utf-8")

    _systemctl(["daemon-reload"], user=False)
    code, output = _systemctl(["enable", UPDATE_PATH], user=False)
    if code != 0:
        return False, "systemctl enable failed: {}".format(output)
    code, output = _systemctl(["restart", UPDATE_PATH], user=False)
    if code != 0:
        return False, "systemctl restart failed: {}".format(output)
    return True, str(dropin)


def uninstall_system(dropin: Path = SYSTEM_DROPIN) -> Tuple[bool, str]:
    """Stop watching the roots and remove the drop-in."""
    if not dropin.is_file():
        return True, "nothing installed"

    _systemctl(["disable", "--now", UPDATE_PATH], user=False)
    dropin.unlink()
    try:
        dropin.parent.rmdir()
    except OSError:
        pass  # Keep the directory if another drop-in still lives there.
    _systemctl(["daemon-reload"], user=False)
    return True, "removed {}".format(dropin)


def install(roots: List[Path], repo: Path, config_path: Path) -> Tuple[bool, str]:
    directory = unit_dir()
    directory.mkdir(parents=True, exist_ok=True)

    for name, text in build_units(roots, repo, config_path,
                                  sys.executable).items():
        (directory / name).write_text(text, encoding="utf-8")

    _systemctl(["daemon-reload"])
    code, output = _systemctl(["enable", "--now"] + list(UNITS))
    if code != 0:
        return False, "systemctl enable failed: {}".format(output)
    return True, str(directory)


def uninstall() -> Tuple[bool, str]:
    _systemctl(["disable", "--now"] + list(UNITS))
    directory = unit_dir()
    removed = 0
    for name in FILES:
        path = directory / name
        if path.is_file():
            path.unlink()
            removed += 1
    _systemctl(["daemon-reload"])
    if removed:
        return True, "removed {} unit file(s) from {}".format(removed, directory)
    return True, "nothing installed"


def status() -> str:
    parts = []
    for unit in UNITS:
        _code, output = _systemctl(["is-active", unit])
        state = output.splitlines()[0] if output else "unknown"
        parts.append("{} {}".format(unit, state))
    return "; ".join(parts)
