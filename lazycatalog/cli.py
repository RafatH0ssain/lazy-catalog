"""Command line entry point."""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import catalog, config, llm, omdb, scan, tmdb, trash
from .lock import AlreadyRunning, held


def _say(message: str = "") -> None:
    print(message, flush=True)


def _ask(prompt: str, default: str = "") -> str:
    suffix = " [{}]".format(default) if default else ""
    try:
        answer = input("{}{}: ".format(prompt, suffix)).strip()
    except EOFError:
        return default
    return answer or default


# -- init --------------------------------------------------------------

def _key_shape(key: str) -> str:
    """Guess which service a key belongs to, from its shape alone.

    A TMDB v3 key is 32 hex characters and a v4 token is a JWT; an OMDb key is
    eight. Telling someone they pasted the right key at the wrong prompt is a
    great deal more useful than "rejected".
    """
    key = (key or "").strip()
    if key.startswith("ey") and key.count(".") == 2:
        return "tmdb"
    if re.fullmatch(r"[0-9a-fA-F]{32}", key):
        return "tmdb"
    if re.fullmatch(r"[0-9a-zA-Z]{8}", key):
        return "omdb"
    return "unknown"


def _prompt_key(label: str, current: str) -> str:
    prompt = "{} key [enter to keep existing]: ".format(label) if current \
        else "{} key: ".format(label)
    try:
        return getpass.getpass(prompt).strip() or current
    except (EOFError, KeyboardInterrupt):
        return current


def cmd_key(args: argparse.Namespace) -> int:
    """Set one API key without walking through the whole of init."""
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        _say(str(exc))
        return 1

    service = args.service
    field = "tmdb_api_key" if service == "tmdb" else "omdb_api_key"
    label = "TMDB" if service == "tmdb" else "OMDb"

    _say("Paste your {} key. Typing is hidden.".format(label))
    key = _prompt_key(label, cfg.get(field) or "")
    if not key:
        _say("Nothing entered; unchanged.")
        return 1

    shape = _key_shape(key)
    if shape != "unknown" and shape != service:
        other = "OMDb" if shape == "omdb" else "TMDB"
        _say("  ✗ That looks like a {} key, not a {} one. Nothing saved.".format(
            other, label))
        _say("    Try: lazy-catalog key {}".format(shape))
        return 1

    if service == "tmdb":
        try:
            tmdb.Client(key).verify()
        except tmdb.AuthError:
            _say("  ✗ TMDB rejected that key.")
            return 1
        except tmdb.TMDBError as exc:
            _say("  ! Couldn't reach TMDB to check it ({}). Saving anyway.".format(exc))
    else:
        try:
            omdb.Client(key).verify()
        except omdb.AuthError:
            _say("  ✗ OMDb rejected that key.")
            _say("    New OMDb keys need the activation link in the email they")
            _say("    sent you — until you click it, the key returns 'Invalid'.")
            return 1
        except Exception as exc:
            _say("  ! Couldn't reach OMDb to check it ({}). Saving anyway.".format(exc))

    cfg[field] = key
    config.save(cfg)
    _say("  ✓ Saved to {}".format(config.config_path()))
    if service == "omdb":
        _say("Run `lazy-catalog update` to backfill scores across the library.")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """Interactive setup. The API key is never echoed or passed as an argument."""
    existing: Dict[str, Any] = {}
    if config.exists():
        try:
            existing = config.load()
            _say("Updating existing config at {}".format(config.config_path()))
        except config.ConfigError:
            _say("Existing config is unreadable; starting fresh.")
    _say()

    library = _ask("Library folder", str(existing.get("library_path", "~/TV")))
    if not Path(library).expanduser().is_dir():
        _say("  ! {} doesn't exist yet — that's fine, but nothing will be "
             "catalogued until it does.".format(library))

    _say()
    _say("TMDB API key (themoviedb.org → Settings → API).")
    _say("Typing is hidden, and the key is written to a file only you can read.")
    current = existing.get("tmdb_api_key") or ""
    prompt = "TMDB key [keep existing]: " if current else "TMDB key: "
    try:
        key = getpass.getpass(prompt).strip() or current
    except (EOFError, KeyboardInterrupt):
        _say("\nCancelled.")
        return 1
    if not key:
        _say("A key is required. Get one free at "
             "https://www.themoviedb.org/settings/api")
        return 1

    if _key_shape(key) == "omdb":
        _say("  ✗ That is eight characters, which is an OMDb key — TMDB keys are")
        _say("    32, or a long token starting 'ey'. The OMDb question is next;")
        _say("    press enter here to keep your existing TMDB key.")
        return 1

    _say("Checking the key with TMDB...")
    try:
        tmdb.Client(key).verify()
    except tmdb.AuthError:
        _say("  ✗ TMDB rejected that key. Check you copied the whole thing.")
        return 1
    except tmdb.TMDBError as exc:
        _say("  ! Couldn't reach TMDB to check it ({}). Saving anyway.".format(exc))
    else:
        _say("  ✓ Key works.")

    _say()
    _say("OMDb API key, for Rotten Tomatoes and Metacritic scores (optional).")
    _say("Free at https://www.omdbapi.com/apikey.aspx — press enter to skip.")
    current_omdb = existing.get("omdb_api_key") or ""
    try:
        omdb_key = getpass.getpass(
            "OMDb key [keep existing]: " if current_omdb else "OMDb key: ").strip()
    except (EOFError, KeyboardInterrupt):
        omdb_key = ""
    omdb_key = omdb_key or current_omdb
    if omdb_key:
        try:
            omdb.Client(omdb_key).verify()
        except omdb.AuthError:
            _say("  ✗ OMDb rejected that key. Saving without it.")
            omdb_key = ""
        except Exception as exc:              # network, not the key's fault
            _say("  ! Couldn't reach OMDb to check it ({}). Saving anyway.".format(exc))
        else:
            _say("  ✓ Key works.")
    else:
        _say("  Skipped — no critic scores.")

    host = existing.get("ollama_host", config.DEFAULTS["ollama_host"])
    model = existing.get("ollama_model", config.DEFAULTS["ollama_model"])
    models = llm.list_models(host)
    _say()
    if models:
        _say("Ollama models available:")
        for index, name in enumerate(models, 1):
            marker = " (current)" if name == model else ""
            _say("  {}. {}{}".format(index, name, marker))
        choice = _ask("Model to use for mood tags and picks", model)
        if choice.isdigit() and 1 <= int(choice) <= len(models):
            model = models[int(choice) - 1]
        elif choice:
            model = choice
    else:
        _say("! Ollama isn't answering at {} — keeping {}.".format(host, model))
        _say("  Mood tags and lazy-pick need it; everything else works without.")

    cfg = dict(config.DEFAULTS)
    cfg.update(existing)
    cfg.update({
        "library_path": library,
        "tmdb_api_key": key,
        "omdb_api_key": omdb_key,
        "ollama_host": host,
        "ollama_model": model,
    })
    path = config.save(cfg)
    repo = Path(__file__).resolve().parent.parent
    _say()
    _say("Saved {} (mode 600).".format(path))
    _say()
    # Without these the commands only exist as paths inside the checkout, which
    # is the easiest step in the whole setup to skip and the most confusing to
    # debug — `movies` simply reports command not found.
    _say("Add the commands to your shell, if you haven't already:")
    _say()
    for name in ("lazy-catalog", "lazy-pick", "movies"):
        _say('    echo \'alias {}="{}/scripts/{}"\' >> ~/.zshrc'.format(
            name, repo, name))
    _say()
    _say("Then `source ~/.zshrc` and run: lazy-catalog update")
    return 0


# -- update / rebuild --------------------------------------------------

def _enricher(cfg: Dict[str, Any], report, use_llm: bool = True):
    """Build the callback that fills a record in from TMDB, ffprobe and ollama."""
    client: Optional[tmdb.Client] = None
    try:
        client = tmdb.Client(cfg["tmdb_api_key"], cfg.get("language", "en-US"))
    except tmdb.AuthError as exc:
        report("! {}".format(exc))

    # Optional: no key simply means no critic scores.
    scorer: Optional[omdb.Client] = None
    if cfg.get("omdb_api_key"):
        try:
            scorer = omdb.Client(cfg["omdb_api_key"])
        except omdb.AuthError as exc:
            report("! {}".format(exc))

    posters = config.state_dir(cfg) / "posters"
    host = cfg["ollama_host"]
    model = cfg["ollama_model"]

    def enrich(record: Dict[str, Any], entry) -> None:
        # Tech specs are handled by the local-facts pass, which refreshes them
        # on every run rather than only at first sight.

        def _lookup(title: str, year: Optional[int]) -> Optional[Dict[str, Any]]:
            try:
                return client.lookup(title, year, record.get("kind", "film"))
            except tmdb.TMDBError as exc:
                report("  ! {}: {}".format(title, exc))
                return None

        # 1. Facts first: a folder can be low confidence only because it has no
        # year, and the parser may already have read its name correctly.
        found: Optional[Dict[str, Any]] = None
        if client is not None:
            found = _lookup(record["title"], record.get("year"))

        # 2. Only a name TMDB couldn't read gets one model opinion.
        if not found and entry.parsed.confidence == "low" and use_llm:
            guessed = llm.clean_name(host, model, entry.key)
            if guessed and guessed[0].lower() != record["title"].lower():
                record["title"], record["year"] = guessed
                report("  named by model: {} -> {}".format(entry.key, guessed[0]))
                if client is not None:
                    found = _lookup(record["title"], record.get("year"))

        # 3. Apply whichever lookup found something.
        if client is not None:
            if found:
                poster_url = found.pop("poster_url", None)
                found_year = found.pop("year", None)
                record.update({k: v for k, v in found.items() if v not in (None, [], "")})
                if found_year and not record.get("year"):
                    record["year"] = found_year
                record["enriched"] = True
                if poster_url:
                    target = posters / "{}.jpg".format(record["tmdb_id"])
                    if target.is_file() or tmdb.download_poster(poster_url, target):
                        record["poster"] = "posters/{}.jpg".format(record["tmdb_id"])
            else:
                record.setdefault("issues", []).append("no TMDB match")
                report("  ? no TMDB match for {}".format(record["title"]))

        # 4. Critic scores, looked up by the IMDb id TMDB just gave us.
        if scorer is not None and record.get("imdb_id") and not record.get("ratings"):
            try:
                found = scorer.ratings(record["imdb_id"])
            except omdb.AuthError as exc:
                report("  ! {}".format(exc))
            else:
                if found:
                    record["ratings"] = found

        # 5. Opinions last, and only when there's something to react to.
        if use_llm and not record.get("moods"):
            record["moods"] = llm.mood_tags(
                host, model, record["title"], record.get("year"),
                record.get("genres") or [], record.get("overview") or "")

    return enrich


def _run(cfg: Dict[str, Any], args: argparse.Namespace, rebuild: bool) -> int:
    if cfg.get("remote_url"):
        _say("This machine reads the catalogue from {}; the server there builds it, so nothing is scanned here.".format(cfg["remote_url"]))
        return 1

    report = (lambda m: None) if args.quiet else _say
    enrich = None if args.no_enrich else _enricher(cfg, report, use_llm=not args.no_llm)

    kwargs: Dict[str, Any] = {"enrich": enrich, "report": report}
    if args.now:
        kwargs["settle_rounds"] = 0
        kwargs["force_ready"] = True

    lock_path = config.state_dir(cfg) / catalog.LOCK_NAME
    try:
        with held(lock_path):
            runner = catalog.rebuild if rebuild else catalog.update
            result = runner(cfg, **kwargs)
    except AlreadyRunning as exc:
        _say("Skipping: {}".format(exc))
        return 0
    except FileNotFoundError as exc:
        _say(str(exc))
        return 1

    if not args.quiet:
        _say()
        _say("{} titles in {}".format(result["total"], result["contents"]))
        if result["added"]:
            _say("added {}".format(len(result["added"])))
        if result["removed"]:
            _say("removed {}".format(len(result["removed"])))
        if result["pending"]:
            _say("{} still downloading, will be picked up later".format(
                len(result["pending"])))
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    return _run(config.load(), args, rebuild=False)


def cmd_rebuild(args: argparse.Namespace) -> int:
    return _run(config.load(), args, rebuild=True)


def cmd_status(args: argparse.Namespace) -> int:
    from .cache import Cache

    cfg = config.load()
    cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME)
    ready = cache.ready()
    _say("library   {}".format(
        ", ".join(str(root) for root in config.library_roots(cfg))))
    _say("catalog   {}".format(config.catalog_dir(cfg)))
    _say("config    {}".format(config.config_path()))
    _say("model     {}".format(cfg["ollama_model"]))
    _say("titles    {} ready, {} pending".format(ready and len(ready) or 0,
                                                 len(cache) - len(ready)))
    _say("watched   {}".format(sum(1 for r in ready if r.get("watched"))))
    missing = [r["title"] for r in ready if not r.get("enriched")]
    if missing:
        _say("no TMDB   {}".format(", ".join(missing[:8])))
    return 0


def cmd_pick(args: argparse.Namespace) -> int:
    from . import pick
    from .cache import Cache

    cfg = config.load()
    cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME)
    records = cache.ready()
    if args.unwatched:
        records = [r for r in records if not r.get("watched")]
    if args.kind:
        records = [r for r in records if r.get("kind") == args.kind]

    request = " ".join(args.request).strip() or "something good tonight"
    result, error = pick.choose(records, request, cfg["ollama_host"],
                                args.model or cfg["ollama_model"])
    if error:
        _say(error)
        return 1
    _say(pick.format_result(result, records, colour=sys.stdout.isatty()))
    return 0


WATCHLIST_NAME = "WATCHLIST.md"


def _suggest_model(cfg: Dict[str, Any], report) -> str:
    """The model to ask for suggestions, falling back if it isn't pulled.

    The default names a specific model, which is right for quality and wrong
    for anyone cloning this who hasn't pulled it — so an absent model steps
    down to the configured one rather than failing.
    """
    preferred = cfg.get("suggest_model") or cfg["ollama_model"]
    fallback = cfg["ollama_model"]
    if preferred == fallback:
        return preferred

    installed = llm.list_models(cfg["ollama_host"])
    if not installed:
        return preferred          # Ollama is down; let the call report that.
    if preferred in installed:
        return preferred
    if fallback in installed:
        report("{} isn't pulled, using {}. (ollama pull {})".format(
            preferred, fallback, preferred))
        return fallback
    return preferred


def cmd_suggest(args: argparse.Namespace) -> int:
    """Recommend films you don't own, verified against TMDB."""
    from . import render_md, suggest
    from .cache import Cache

    cfg = config.load()
    state = config.state_dir(cfg)
    cache = Cache.load(state / catalog.CACHE_NAME)
    watchlist_path = config.catalog_dir(cfg) / WATCHLIST_NAME

    # Ticks are a human input: read them before the file is rewritten.
    if watchlist_path.is_file():
        ticks = render_md.read_watched(watchlist_path.read_text(encoding="utf-8"))
        for anchor, is_watched in ticks.items():
            entry = cache.watchlist.get(anchor.replace("tmdb:", ""))
            if entry:
                entry["watched"] = is_watched

    if args.replace:
        for key in [k for k, v in cache.watchlist.items() if not v.get("watched")]:
            cache.watchlist.pop(key)

    records = cache.ready()
    try:
        client = tmdb.Client(cfg["tmdb_api_key"], cfg.get("language", "en-US"))
    except tmdb.AuthError as exc:
        _say(str(exc))
        return 1

    model = args.model or _suggest_model(cfg, _say)
    request = " ".join(args.request).strip()
    _say("Reading {} titles and asking {}...".format(len(records), model))

    accepted, dropped, error = suggest.propose(
        records, request, client, cfg["ollama_host"], model, count=args.count,
        owned_ids=cache.owned_ids(), known_ids=cache.suggested_ids(),
        avoid=[e.get("title") or "" for e in cache.watchlist_entries()])
    if error:
        _say(error)
        return 1

    _say()
    if not accepted:
        _say("Nothing survived checking against TMDB.")
    for entry in accepted:
        facts = []
        if entry.get("genres"):
            facts.append(", ".join(entry["genres"][:3]))
        if entry.get("runtime"):
            facts.append(render_md.human_duration(entry["runtime"]))
        if entry.get("rating"):
            facts.append("★ {:.1f}".format(float(entry["rating"])))
        heading = entry["title"]
        if entry.get("year"):
            heading += " ({})".format(entry["year"])
        _say("  {}{}".format(heading, "  " + " · ".join(facts) if facts else ""))
        if entry.get("why"):
            _say("    {}".format(entry["why"]))
        if entry.get("director"):
            _say("    dir. {}".format(entry["director"]))
        _say()

    if dropped and args.verbose:
        _say("Not shown:")
        for title, reason in dropped:
            _say("  {} — {}".format(title, reason))
        _say()
    elif dropped:
        invented = sum(1 for _, r in dropped if "no such film" in r)
        owned = sum(1 for _, r in dropped if "library" in r or "watchlist" in r)
        notes = []
        if invented:
            notes.append("{} didn't exist on TMDB".format(invented))
        if owned:
            notes.append("{} you already have".format(owned))
        if notes:
            _say("({}; --verbose to list them)".format(", ".join(notes)))
            _say()

    if args.no_save or not accepted:
        return 0

    for entry in accepted:
        cache.add_suggestion(entry)
    cache.save()
    watchlist_path.write_text(
        render_md.render_watchlist(cache.watchlist_entries()), encoding="utf-8")
    _say("Added to {}".format(watchlist_path))
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    from .cache import Cache

    cfg = config.load()
    cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME)
    path = catalog.write_web(cfg, cache.ready())
    print(path)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Serve the library page locally, so its mutating controls work."""
    import errno
    import subprocess as sp

    from . import serve

    cfg = config.load()
    port = cfg["serve_port"] if args.port is None else args.port
    host = cfg["serve_host"] if args.host is None else args.host
    url = "http://{}:{}/".format(host, port)

    def show() -> None:
        if not args.no_open and sys.platform == "darwin":
            sp.run(["open", "-a", args.browser, url])

    try:
        server, url, _token = serve.start(cfg, port, host=host)
    except OSError as exc:
        if exc.errno in (errno.EADDRINUSE, errno.EACCES):
            # Something is already serving here: show that one rather than
            # failing, which is what you want when you type `movies` twice.
            _say("Already serving {}".format(url))
            show()
            return 0
        raise

    _say("Serving {}  Ctrl+C stops.".format(url))
    if cfg.get("remote_url"):
        _say("Playing in {}; deletes and watched changes go to {}".format(
            cfg.get("player") or "VLC", cfg["remote_url"]))
    show()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _say("\nStopped.")
    finally:
        server.server_close()
    return 0


def _match_records(records, needle: str):
    """Records whose title or folder name contains `needle`.

    An exact title match wins outright, so "Her" does not drag in
    "Hereditary" and force you to disambiguate something unambiguous.
    """
    needle = needle.strip().lower()
    if not needle:
        return []
    exact = [r for r in records if (r.get("title") or "").lower() == needle]
    if exact:
        return exact
    return [r for r in records
            if needle in (r.get("title") or "").lower()
            or needle in r["key"].lower()]


def delete_title(cfg, needle: str, force: bool = False, confirm=input,
                 trasher=trash.move, report=_say) -> int:
    """Move one title to the Trash and drop it from the catalogue."""
    from . import render_md
    from .cache import Cache

    state = config.state_dir(cfg)
    cache = Cache.load(state / catalog.CACHE_NAME)

    matches = _match_records(cache.ready(), needle)
    if not matches:
        report("Nothing in the catalogue matches {!r}.".format(needle))
        return 1
    if len(matches) > 1:
        report("{!r} matches {} titles — be more specific:".format(
            needle, len(matches)))
        for record in matches:
            report("  {}  ({})".format(record.get("title") or record["key"],
                                       record["key"]))
        return 1

    record = matches[0]
    label = record.get("title") or record["key"]
    if record.get("year"):
        label += " ({})".format(record["year"])
    report("{}  {}".format(label, render_md.human_size(record.get("total_size") or 0)))
    report("  {}".format(catalog.title_path(cfg, record)))

    if not force:
        answer = confirm("Move to {}? [y/N] ".format(config.trash_dir(cfg)))
        if str(answer).strip().lower() not in ("y", "yes"):
            report("Left alone.")
            return 1

    done, message = catalog.delete_by_key(cfg, record["key"], trasher=trasher)
    report(message)
    return 0 if done else 1


def cmd_delete(args: argparse.Namespace) -> int:
    return delete_title(config.load(), " ".join(args.name), force=args.force)


def _require_root() -> bool:
    if os.geteuid() != 0:
        _say("Run this with sudo: it writes to /etc/systemd/system.")
        return False
    return True


def cmd_install(args: argparse.Namespace) -> int:
    from . import install as installer

    if args.system:
        if not _require_root():
            return 1
        os.environ.setdefault("LAZY_CATALOG_CONFIG", str(installer.SYSTEM_CONFIG))

    cfg = config.load()
    roots = config.library_roots(cfg)
    for root in roots:
        if not root.is_dir():
            _say("Library folder {} doesn't exist yet.".format(root))
            return 1

    if args.system:
        ok, detail = installer.install_system(roots)
        if not ok:
            _say(detail)
            return 1
        _say("Watching {}".format(", ".join(str(root) for root in roots)))
        _say("Drop-in: {}".format(detail))
        _say("Logs: journalctl -u lazy-catalog-update -u lazy-catalog-serve")
        return 0

    repo = Path(__file__).resolve().parent.parent
    ok, detail = installer.install(roots, repo, config.config_path())
    if not ok:
        _say(detail)
        return 1
    _say("Watching {}".format(", ".join(str(root) for root in roots)))
    _say("Units: {}".format(detail))
    _say("It runs when a title is added or removed, plus every 30 minutes as a backstop.")
    _say("Logs: journalctl --user -u lazy-catalog-update -u lazy-catalog-serve")
    _say(installer.status())
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    from . import install as installer

    if args.system:
        if not _require_root():
            return 1
        ok, detail = installer.uninstall_system()
        if detail == "nothing installed":
            _say("Nothing installed.")
        else:
            _say("Removed {}.".format(detail))
        return 0 if ok else 1

    ok, detail = installer.uninstall()
    _say("Stopped watching. Removed {}".format(detail))
    return 0 if ok else 1


def cmd_offer(args: argparse.Namespace) -> int:
    """Ask about missing subtitles, or manage the LaunchAgent that does."""
    from . import offer, subs

    if sys.platform != "darwin":
        _say("Offering subtitles needs macOS.")
        return 1

    if args.uninstall:
        ok, detail = offer.uninstall()
        if not ok:
            _say(detail)
            return 1
        if detail == "nothing installed":
            _say("Nothing installed.")
        else:
            _say("Stopped offering subtitles. Removed {}.".format(detail))
        return 0

    cfg = config.load()

    if args.install:
        if not cfg.get("offer_subtitles"):
            _say('Set "offer_subtitles": true in {} first.'.format(
                config.config_path()))
            return 1
        if not subs.available():
            _say("subliminal isn't installed. Add it with:")
            _say("    uv tool install subliminal")
            return 1
        ok, detail = offer.install()
        if not ok:
            _say(detail)
            return 1
        _say("Offering subtitles every 5 minutes. Plist: {}".format(detail))
        return 0

    if not cfg.get("offer_subtitles"):
        _say('Offering subtitles is off. Set "offer_subtitles": true in {}.'.format(
            config.config_path()))
        return 0
    if not subs.available():
        _say("subliminal isn't installed. Add it with:")
        _say("    uv tool install subliminal")
        return 1

    # A lock beside offers.json keeps a launchd run and a manual one from
    # putting two dialogs for the same title on screen.
    try:
        with held(offer.lock_path()):
            offer.check(cfg, offer.ask_dialog, offer.notify_mac)
    except AlreadyRunning:
        return 0
    except (offer.StateError, offer.DialogError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def cmd_subs(args: argparse.Namespace) -> int:
    from . import scan, subs
    from .cache import Cache

    cfg = config.load()
    if not subs.available():
        _say("subliminal isn't installed. Add it with:")
        _say("    uv tool install subliminal")
        return 1

    cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME)
    wanted = subs.candidates(cache.ready())
    if args.title:
        needle = args.title.lower()
        wanted = [r for r in wanted if needle in (r.get("title") or "").lower()]
    if args.kind:
        wanted = [r for r in wanted if r.get("kind") == args.kind]
    if not wanted:
        _say("Nothing is missing subtitles.")
        return 0

    # Work out the real size of the job first. A single ten-season series is
    # hundreds of episodes, and the free providers are rate limited per day, so
    # sweeping the whole library would spend the quota before it got anywhere
    # useful.
    jobs = []
    for record in wanted:
        target = catalog.title_path(cfg, record)
        if target is None or not target.exists():
            continue
        for video in scan.scan_folder(target).videos:
            jobs.append((record, video.path))

    languages = args.lang or cfg.get("subtitle_languages") or ["en"]
    _say("{} file(s) across {} title(s) have no subtitles:".format(
        len(jobs), len(wanted)))
    for record in wanted:
        count = sum(1 for r, _ in jobs if r["key"] == record["key"])
        _say("  {:>4} × {}".format(count, record.get("title") or record["key"]))
    _say()

    if args.dry_run:
        _say("Nothing downloaded. Drop --dry-run to fetch {} subtitles.".format(
            "/".join(languages)))
        return 0

    if len(jobs) > args.max and not args.title:
        _say("That's more than --max ({}), and free subtitle providers cap how".format(
            args.max))
        _say("many you can pull per day. Narrow it down or raise the ceiling:")
        _say("    lazy-catalog subs --films")
        _say("    lazy-catalog subs --title \"Her\"")
        _say("    lazy-catalog subs --max {}".format(len(jobs)))
        return 1

    _say("Fetching {} subtitles...".format("/".join(languages)))
    found = 0
    for record, path in jobs[:args.max]:
        ok, detail = subs.fetch(path, languages)
        _say("  {} {} — {}".format("✓" if ok else "·", path.name, detail))
        found += 1 if ok else 0

    _say()
    _say("{} of {} found. Run `lazy-catalog update` to record them.".format(
        found, len(jobs[:args.max])))
    return 0


def cmd_nfo(args: argparse.Namespace) -> int:
    from . import nfo
    from .cache import Cache

    cfg = config.load()
    state = config.state_dir(cfg)
    cache = Cache.load(state / catalog.CACHE_NAME)

    written = 0
    for record in cache.ready():
        if not record.get("enriched"):
            continue
        target = catalog.title_path(cfg, record)
        if target is None or not target.exists():
            continue
        poster = state / record["poster"] if record.get("poster") else None
        written_to = nfo.write(record, target, poster)
        written += 1
        if not args.quiet:
            _say("  {}".format(written_to))

    _say("Wrote {} sidecar file(s). Jellyfin, Kodi and Plex will read these."
         .format(written))
    return 0


def cmd_suggest_renames(args: argparse.Namespace) -> int:
    """Report only. This never touches a file — see README for why."""
    from .cache import Cache

    cfg = config.load()
    cache = Cache.load(config.state_dir(cfg) / catalog.CACHE_NAME)

    suggestions = []
    for record in sorted(cache.ready(), key=lambda r: r["key"].lower()):
        target = catalog.title_path(cfg, record)
        if target is None:
            continue
        ideal = _ideal_name(record)
        if ideal != record["key"]:
            suggestions.append((record["key"], ideal, target.parent))

    if not suggestions:
        _say("Every folder is already named the way a media server expects.")
        return 0

    _say("These folder names could be tidier. Nothing has been changed —")
    _say("copy any line you want and run it yourself.")
    _say()
    for current, ideal, base in suggestions:
        _say("  {}".format(current))
        _say("    -> {}".format(ideal))
        _say('    mv {} {}'.format(
            _shell_quote(str(base / current)), _shell_quote(str(base / ideal))))
        _say()
    _say("Two things worth knowing before you rename anything:")
    _say("  · the catalogue is keyed on the folder name, so a renamed title")
    _say("    loses its watched tick and is re-catalogued as if it were new;")
    _say("  · `lazy-catalog nfo` gets you media-server recognition without")
    _say("    touching a single filename, which is usually the better trade.")
    return 0


def _ideal_name(record: Dict[str, Any]) -> str:
    """What this title's folder — or file — would ideally be called.

    A loose film keeps its extension: renaming "Film.2026.mkv" to "Film (2026)"
    would leave a file nothing can play.
    """
    title = (record.get("title") or record["key"]).replace("/", "-")
    year = record.get("year")
    ideal = "{} ({})".format(title, year) if year else title
    suffix = Path(record["key"]).suffix
    if suffix.lower() in scan.VIDEO_EXTS:
        ideal += suffix
    return ideal


def _shell_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lazy-catalog",
        description="Catalogue a local film and TV library into CONTENTS.md.")
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("init", help="set up the config and API keys")

    keyer = subparsers.add_parser("key", help="set one API key on its own")
    keyer.add_argument("service", choices=("tmdb", "omdb"),
                       help="which key to replace")

    for name, help_text in (("update", "catalogue new folders"),
                            ("rebuild", "discard the cache and start over")):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--now", action="store_true",
                         help="skip the wait for downloads to settle")
        sub.add_argument("--quiet", action="store_true", help="only report errors")
        sub.add_argument("--no-enrich", action="store_true",
                         help="filesystem only: no TMDB, no model")
        sub.add_argument("--no-llm", action="store_true",
                         help="TMDB facts but no mood tags")

    subparsers.add_parser("status", help="show what the catalogue knows")

    picker = subparsers.add_parser(
        "pick", help="ask the local model what to watch")
    picker.add_argument("request", nargs="*",
                        help="what you're in the mood for, in plain English")
    picker.add_argument("--unwatched", action="store_true",
                        help="only consider things you haven't ticked off")
    picker.add_argument("--films", dest="kind", action="store_const", const="film",
                        help="films only")
    picker.add_argument("--series", dest="kind", action="store_const", const="series",
                        help="series only")
    picker.add_argument("--model", help="override the configured Ollama model")
    picker.set_defaults(kind=None)

    suggester = subparsers.add_parser(
        "suggest", help="recommend films you don't own yet")
    suggester.add_argument("request", nargs="*",
                           help="a genre, a mood, or nothing at all")
    suggester.add_argument("-n", "--count", type=int, default=5,
                           help="how many to suggest (default: 5)")
    suggester.add_argument("--model", help="override the configured Ollama model")
    suggester.add_argument("--no-save", action="store_true",
                           help="print without touching WATCHLIST.md")
    suggester.add_argument("--replace", action="store_true",
                           help="clear unticked watchlist entries first")
    suggester.add_argument("--verbose", action="store_true",
                           help="list what was dropped and why")

    subparsers.add_parser("web", help="rebuild the browsable page and print its path")

    server = subparsers.add_parser(
        "serve", help="serve the library page (LAN or localhost)")
    server.add_argument("--port", type=int, default=None,
                        help="port to listen on (default: from config)")
    server.add_argument("--host", default=None,
                        help="address to bind (default: from config)")
    server.add_argument("--browser", default="Safari", help="browser to open")
    server.add_argument("--no-open", action="store_true",
                        help="start the server without opening a browser")

    remover = subparsers.add_parser(
        "delete", help="move a title to the Trash and drop it from the catalogue")
    remover.add_argument("name", nargs="+", help="part of the title or folder name")
    remover.add_argument("--force", action="store_true",
                         help="skip the confirmation")

    installer_cmd = subparsers.add_parser(
        "install", help="watch the library and serve the page (systemd units)")
    installer_cmd.add_argument(
        "--system", action="store_true",
        help="install the packaged system units (run with sudo)")
    uninstaller_cmd = subparsers.add_parser(
        "uninstall", help="stop watching the library")
    uninstaller_cmd.add_argument(
        "--system", action="store_true",
        help="remove the system path-unit drop-in (run with sudo)")

    sub_cmd = subparsers.add_parser("subs", help="download missing subtitles")
    sub_cmd.add_argument("--lang", action="append",
                         help="language code, repeatable (default: from config)")
    sub_cmd.add_argument("--title", help="only this title")
    sub_cmd.add_argument("--dry-run", action="store_true",
                         help="list what's missing without downloading")
    sub_cmd.add_argument("--max", type=int, default=25,
                         help="most files to fetch in one run (default: 25)")
    sub_cmd.add_argument("--films", dest="kind", action="store_const", const="film",
                         help="films only, skipping series")
    sub_cmd.add_argument("--series", dest="kind", action="store_const", const="series",
                         help="series only")
    sub_cmd.set_defaults(kind=None)

    offer_cmd = subparsers.add_parser(
        "offer", help="ask about missing subtitles (macOS)")
    offer_group = offer_cmd.add_mutually_exclusive_group()
    offer_group.add_argument("--install", action="store_true",
                             help="run the check every 5 minutes via launchd")
    offer_group.add_argument("--uninstall", action="store_true",
                             help="stop the launchd job and remove its plist")

    nfo_cmd = subparsers.add_parser(
        "nfo", help="write .nfo sidecars for Jellyfin, Kodi and Plex")
    nfo_cmd.add_argument("--quiet", action="store_true")

    subparsers.add_parser(
        "suggest-renames", help="report tidier folder names without changing anything")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    handlers = {
        "init": cmd_init,
        "key": cmd_key,
        "update": cmd_update,
        "rebuild": cmd_rebuild,
        "status": cmd_status,
        "pick": cmd_pick,
        "web": cmd_web,
        "serve": cmd_serve,
        "suggest": cmd_suggest,
        "delete": cmd_delete,
        "install": cmd_install,
        "uninstall": cmd_uninstall,
        "subs": cmd_subs,
        "offer": cmd_offer,
        "nfo": cmd_nfo,
        "suggest-renames": cmd_suggest_renames,
    }
    try:
        return handlers[args.command](args)
    except config.ConfigError as exc:
        _say(str(exc))
        return 1
    except KeyboardInterrupt:
        _say("\nStopped.")
        return 130
