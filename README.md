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

## Debian/Ubuntu

I also package it as a `.deb` that runs as a system service under its own user. Each tagged
release attaches the `.deb`; `dpkg-buildpackage -us -uc -b` builds it locally. CI builds it on
Ubuntu 26.04, runs lintian, then installs, runs, reinstalls, removes and purges it on a machine
with real systemd ([scripts/deb-smoke-test](scripts/deb-smoke-test)). Setup is in
[debian/README.Debian](debian/README.Debian), and moving tuf over is in
[docs/debian-migration.md](docs/debian-migration.md).
