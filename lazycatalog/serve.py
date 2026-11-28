"""Serve the library page and its two mutating endpoints.

This serves the browsable page plus /delete and /watched. Both endpoints take
a cache key, never a path, and resolve it themselves — a crafted request must
not be able to move an arbitrary folder or mark something it didn't name. A
per-run token, embedded only in the page this server serves, is required on
every mutating request.

The server may be bound to the LAN address so the page works on other devices
on the home network. Anyone who can load the page can use those endpoints, so
do not expose it to the internet.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from . import catalog, config, jellyfin, lock, render_web, trash
from .cache import Cache

MAX_BODY = 4096
LOOKUP_CACHE_SECONDS = 300


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, cfg: Dict[str, Any], token: str,
                 trasher=None, jellyfin_lookup=None, **kwargs: Any):
        self.cfg = cfg
        self.token = token
        self.trasher = trasher or trash.move
        self.jellyfin_lookup = jellyfin_lookup or (lambda: {})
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

    def _authorised(self) -> bool:
        if self.headers.get("X-Lazy-Token") != self.token:
            return False
        # A page on another origin must not be able to drive this, even if it
        # somehow learned the token. When bound to the LAN, the Host header is
        # what a browser considers this page's origin.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return False
        return True

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            cache = Cache.load(config.state_dir(self.cfg) / catalog.CACHE_NAME)
            # Rendered per request so the page is never stale, and so the token
            # lives only in what is served rather than on disk.
            ids = self.jellyfin_lookup()
            html = render_web.render(
                cache.ready(), token=self.token,
                jellyfin_url=self.cfg.get("jellyfin_url") or "",
                jellyfin_ids=ids).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html)
            return
        super().do_GET()

    def do_POST(self) -> None:
        if self.path not in ("/delete", "/watched"):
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
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            key = str(payload["key"])
        except (ValueError, KeyError, TypeError):
            self._json(400, {"ok": False, "error": "Bad request."})
            return
        if self.path == "/watched" and not isinstance(payload.get("watched"), bool):
            self._json(400, {"ok": False, "error": "Bad request."})
            return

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
          trasher=None, jellyfin_lookup: Optional[Callable[[], Dict[str, str]]] = None
          ) -> Tuple[ThreadingHTTPServer, str, str]:
    """Start the server on `host`. Returns (server, url, token)."""
    token = secrets.token_urlsafe(24)
    if jellyfin_lookup is None:
        jellyfin_lookup = _cached_ids(cfg)
    handler = partial(Handler, cfg=cfg, token=token, trasher=trasher,
                      jellyfin_lookup=jellyfin_lookup)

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
