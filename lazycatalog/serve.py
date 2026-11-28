"""Serve the library page and its endpoints.

This serves the browsable page plus /play, /delete and /watched. Every endpoint
takes a cache key, never a path, and resolves it itself — a crafted request
must not be able to open an arbitrary file, move an arbitrary folder or mark
something it didn't name. A per-run token, embedded only in the page this
server serves, is required on every request.

A client reads the catalogue from a mounted share and forwards /delete and
/watched to the server that owns it. The server may be bound to the LAN address
so the page works on other devices on the home network. Anyone who can load the
page can use those endpoints, so do not expose it to the internet.
"""

from __future__ import annotations

import hmac
import json
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from functools import partial
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse, urlsplit

from . import catalog, config, jellyfin, lock, render_web, scan, trash, vlc
from .cache import Cache

MAX_BODY = 4096
LOOKUP_CACHE_SECONDS = 300


def _launch(path: Path, player: str) -> Tuple[bool, str]:
    try:
        done = subprocess.run(["open", "-a", player, str(path)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if done.returncode != 0:
        return False, done.stdout.decode("utf-8", "replace").strip() or "open failed"
    return True, "Playing {} in {}".format(path.name, player)


class Player:
    """Resolves a cache key to a real file and hands it to a macOS app."""

    def __init__(self, cfg: Dict[str, Any], launcher=None, vlc_prefs=None):
        self.cfg = cfg
        self.player = cfg.get("player") or "VLC"
        self.launcher = launcher or partial(_launch, player=self.player)
        self.vlc_prefs = vlc_prefs

    def _title(self, key: str) -> Tuple[Optional[Dict[str, Any]], Optional[Path],
                                       Optional[str]]:
        """The cached record and its folder on disk, or a reason it isn't there."""
        cache = Cache.load(config.state_dir(self.cfg) / catalog.CACHE_NAME,
                           readonly=True)
        record = cache.get(key)
        if record is None:
            return None, None, "That title isn't in the catalogue."
        title = catalog.title_path(self.cfg, record)
        if title is None or not title.exists():
            return None, None, "The file has moved or been deleted."
        return record, title, None

    def _lookup(self, key: str) -> Tuple[Optional[Path], Optional[str]]:
        cache = Cache.load(config.state_dir(self.cfg) / catalog.CACHE_NAME,
                           readonly=True)
        record = cache.get(key)
        if record is None:
            return None, "That title isn't in the catalogue."
        relative = record.get("video")
        if not relative:
            return None, "No video file was found for {}.".format(
                record.get("title") or key)

        title = catalog.title_path(self.cfg, record)
        if title is None:
            return None, "The file has moved or been deleted."
        base = title.parent
        path = (base / relative).resolve()
        # The key came from the page, but the path must still be proved to sit
        # inside the title's root: a crafted cache or a symlink could point
        # anywhere.
        try:
            path.relative_to(base.resolve())
        except ValueError:
            return None, "That file is outside the library."
        if not path.is_file():
            return None, "The file has moved or been deleted."
        return path, None

    def episodes(self, key: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """List a series' video files with VLC's stopped-at position for each."""
        record, title, error = self._title(key)
        if error:
            return None, error
        if record.get("kind") != "series":
            return None, "That title isn't a series."

        entry = scan.scan_folder(title)
        videos = sorted(entry.videos, key=lambda v: (
            v.extra, v.season is None, v.season or 0,
            v.episode is None, v.episode or 0, v.path.name.lower()))
        order, positions = vlc.history(self.vlc_prefs)
        newest = {path: i for i, path in enumerate(order)}

        def keys(path: Path) -> Tuple[str, str]:
            return (unicodedata.normalize("NFC", str(path)),
                    unicodedata.normalize("NFC", str(path.resolve())))

        def stopped_at(path: Path) -> Optional[int]:
            for candidate in keys(path):
                if candidate in positions:
                    return positions[candidate]
            return None

        def recency(path: Path) -> int:
            found = [newest[c] for c in keys(path) if c in newest]
            return max(found) if found else -1

        listing = []
        last = None
        last_index = -1
        for video in videos:
            relative = video.path.relative_to(title).as_posix()
            listing.append({
                "path": relative,
                "season": video.season,
                "episode": video.episode,
                "name": video.path.stem,
                "extra": video.extra,
                "position": stopped_at(video.path),
            })
            index = recency(video.path)
            if index > last_index:
                last_index, last = index, relative
        return ({"title": record.get("title") or key, "episodes": listing,
                 "last": last}, None)

    def play(self, key: str, episode: Optional[str] = None) -> Tuple[bool, str]:
        if episode is None:
            path, error = self._lookup(key)
            if error:
                return False, error
            return self.launcher(path)

        record, title, error = self._title(key)
        if error:
            return False, error
        if record.get("kind") != "series":
            return False, "That title isn't a series."
        entry = scan.scan_folder(title)
        allowed = {v.path.relative_to(title).as_posix() for v in entry.videos}
        if episode not in allowed:
            return False, "That episode isn't in this title's folder."
        path = (title / episode).resolve()
        try:
            path.relative_to(title.resolve())
        except ValueError:
            return False, "That file is outside the library."
        if not path.is_file():
            return False, "The file has moved or been deleted."
        return self.launcher(path)


def _unreachable(url: str) -> Tuple[int, Dict[str, Any]]:
    parsed = urlparse(url)
    remote = "{}://{}".format(parsed.scheme, parsed.netloc)
    return 502, {"ok": False,
                 "error": "Couldn't reach the catalogue server at {}.".format(remote),
                 "message": None}


def forward(url: str, body: bytes, token: str, opener=None
            ) -> Tuple[int, Dict[str, Any]]:
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Lazy-Token": token})
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError):
        return _unreachable(url)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _unreachable(url)
    if not isinstance(payload, dict):
        return _unreachable(url)
    return status, payload


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, cfg: Dict[str, Any], token: str,
                 player: Player, trasher=None, jellyfin_lookup=None,
                 can_play: bool = False, **kwargs: Any):
        self.cfg = cfg
        self.token = token
        self.player = player
        self.trasher = trasher or trash.move
        self.jellyfin_lookup = jellyfin_lookup or (lambda: {})
        self.can_play = can_play
        super().__init__(*args, directory=str(config.state_dir(cfg)), **kwargs)

    # Quiet by default; the terminal is the user's, not a request log.
    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _json(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, code: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        supplied = (self.headers.get("X-Lazy-Token") or "").encode("utf-8")
        run_match = hmac.compare_digest(supplied, self.token.encode("utf-8"))
        api_token = self.cfg.get("api_token") or ""
        api_match = bool(api_token) and hmac.compare_digest(
            supplied, api_token.encode("utf-8"))
        if not (run_match or api_match):
            return False
        # A page on another origin must not be able to drive this, even if it
        # somehow learned the token. When bound to the LAN, the Host header is
        # what a browser considers this page's origin.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return False
        return True

    def do_GET(self) -> None:
        split = urlsplit(self.path)
        route = split.path
        if route == "/episodes":
            if not self.can_play:
                self._json(404, {"ok": False, "error": "Unknown endpoint."})
                return
            if not self._authorised():
                self._json(403, {"ok": False, "error": "Not allowed."})
                return
            keys = parse_qs(split.query).get("key", [])
            if len(keys) != 1:
                self._json(400, {"ok": False, "error": "Bad request."})
                return
            listing, error = self.player.episodes(keys[0])
            if error:
                self._json(409, {"ok": False, "error": error})
                return
            payload: Dict[str, Any] = {"ok": True}
            payload.update(listing or {})
            self._json(200, payload)
            return
        if route in ("/", "/index.html"):
            cache_path = config.state_dir(self.cfg) / catalog.CACHE_NAME
            if not cache_path.is_file():
                html = (
                    '<!DOCTYPE html><html><head><meta charset="utf-8">'
                    '<title>Catalogue not reachable</title></head><body>'
                    '<h1>Catalogue not reachable</h1>'
                    "<p>The catalogue isn't reachable at <code>{}</code>. "
                    "Check that the share is mounted, then reload this page.</p>"
                    "</body></html>"
                ).format(escape(str(cache_path.parent)))
                self._html(503, html)
                return
            cache = Cache.load(cache_path, readonly=True)
            # Rendered per request so the page is never stale, and so the token
            # lives only in what is served rather than on disk.
            ids = self.jellyfin_lookup()
            html = render_web.render(
                cache.ready(), token=self.token, can_play=self.can_play,
                jellyfin_url=self.cfg.get("jellyfin_url") or "",
                jellyfin_ids=ids)
            self._html(200, html)
            return
        super().do_GET()

    def do_POST(self) -> None:
        if self.path not in ("/play", "/delete", "/watched"):
            self._json(404, {"ok": False, "error": "Unknown endpoint."})
            return
        if self.path == "/play" and not self.can_play:
            self._json(404, {"ok": False, "error": "Unknown endpoint."})
            return
        if not self._authorised():
            self._json(403, {"ok": False, "error": "Not allowed."})
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self._json(400, {"ok": False, "error": "Bad request."})
            return

        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            key = str(payload["key"])
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            self._json(400, {"ok": False, "error": "Bad request."})
            return
        if self.path == "/watched" and not isinstance(payload.get("watched"), bool):
            self._json(400, {"ok": False, "error": "Bad request."})
            return

        remote_url = self.cfg.get("remote_url") or ""
        if remote_url and self.path in ("/delete", "/watched"):
            status, result = forward(remote_url.rstrip("/") + self.path, raw,
                                     self.cfg.get("api_token") or "")
            self._json(status, result)
            return

        if self.path == "/play":
            episode = payload.get("episode")
            if "episode" in payload and not isinstance(episode, str):
                self._json(400, {"ok": False, "error": "Bad request."})
                return
            ok, message = self.player.play(key, episode)
        else:
            try:
                # The same lock the CLI's update takes, so a web request cannot
                # rewrite CONTENTS.md while a scan is regenerating it.
                with lock.held(config.state_dir(self.cfg) / catalog.LOCK_NAME):
                    if self.path == "/delete":
                        ok, message = catalog.delete_by_key(
                            self.cfg, key, trasher=self.trasher)
                    else:
                        ok, message = catalog.set_watched(
                            self.cfg, key, payload["watched"])
            except lock.AlreadyRunning:
                self._json(409, {"ok": False,
                                 "error": "The catalogue is updating. Try again in a minute."})
                return

        self._json(200 if ok else 409, {"ok": ok,
                                        "error": None if ok else message,
                                        "message": message if ok else None})


def start(cfg: Dict[str, Any], port: int = 0, host: str = "127.0.0.1",
          launcher=None, trasher=None,
          jellyfin_lookup: Optional[Callable[[], Dict[str, str]]] = None,
          vlc_prefs=None) -> Tuple[ThreadingHTTPServer, str, str]:
    """Start the server on `host`. Returns (server, url, token)."""
    token = secrets.token_urlsafe(24)
    can_play = launcher is not None or sys.platform == "darwin"
    player = Player(cfg, launcher=launcher, vlc_prefs=vlc_prefs)
    if jellyfin_lookup is None:
        jellyfin_lookup = _cached_ids(cfg)
    handler = partial(Handler, cfg=cfg, token=token, player=player,
                      trasher=trasher, jellyfin_lookup=jellyfin_lookup,
                      can_play=can_play)

    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    url = "http://{}:{}/".format(host, server.server_address[1])
    return server, url, token


def _cached_ids(cfg: Dict[str, Any]) -> Callable[[], Dict[str, str]]:
    """Resolve Jellyfin item ids at most once every five minutes."""
    guard = threading.Lock()
    cached: Dict[str, str] = {}
    fetched_at = 0.0

    def lookup() -> Dict[str, str]:
        nonlocal cached, fetched_at
        with guard:
            now = time.monotonic()
            if fetched_at and now - fetched_at < LOOKUP_CACHE_SECONDS:
                return cached
            cached = jellyfin.item_ids(
                cfg.get("jellyfin_url") or "",
                cfg.get("jellyfin_api_key") or "",
                {root.name for root in config.library_roots(cfg)})
            fetched_at = time.monotonic()
            return cached

    return lookup


def serve_forever(cfg: Dict[str, Any], port: int = 0) -> Tuple[str, threading.Thread]:
    server, url, _token = start(cfg, port, host=cfg["serve_host"])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return url, thread
