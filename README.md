# lazy-catalog

Turns a folder of films and shows into a browsable page and a `CONTENTS.md` that update
themselves. Facts come from TMDB and ffprobe; a local model only writes mood tags and makes
picks, never facts.

![The library page](docs/library.png)

```bash
git clone https://github.com/RafatH0ssain/lazy-catalog.git && cd lazy-catalog
python3 -m lazycatalog init && python3 -m lazycatalog update && python3 -m lazycatalog serve
```

Python 3.9+, no dependencies, a free TMDB key. ffmpeg, Ollama and an OMDb key are optional.
`python3 -m lazycatalog --help` lists everything else, and `python3 -m unittest discover tests/`
runs the tests.

## Offering to download subtitles (macOS)

Set `"offer_subtitles": true` in the config to get a native dialog when a finished title has
no embedded or sidecar subtitles. The first run only records what is already catalogued, so it
asks about none of it. After that there is one dialog per title with No or Download; No is
permanent, and a dialog left unanswered is retried the next day.

```bash
python3 -m lazycatalog offer              # run one check
python3 -m lazycatalog offer --install    # check every 5 minutes via launchd
python3 -m lazycatalog offer --uninstall  # stop the job
```

This is macOS only. It needs `subliminal` (`uv tool install subliminal`), and
`lazy-catalog subs --title` remains the manual route.

## Debian/Ubuntu

I also package it as a `.deb` that runs as a system service under its own user. Each tagged
release attaches the `.deb`; `dpkg-buildpackage -us -uc -b` builds it locally. CI builds it on
Ubuntu 26.04, runs lintian, then installs, runs, reinstalls, removes and purges it on a machine
with real systemd ([scripts/deb-smoke-test](scripts/deb-smoke-test)). Setup is in
[debian/README.Debian](debian/README.Debian).
