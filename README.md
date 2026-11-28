# lazy-catalog

I had a folder of films and shows with names like `Breaking Bad S01-S05 720p Bluray x265-BMF`
and no idea what was in it, so I built this. It turns the folder into a page I can browse,
plus a `CONTENTS.md`, and keeps both up to date when something lands or gets deleted.

A local model helps out, but it is never asked for a fact. Runtimes, plots, ratings and posters
come from TMDB, and codecs and resolution come from ffprobe reading the actual file. The model
only writes the mood tags and picks something when I can't decide, so when it's wrong it's an
opinion, not an error.

![The library page](docs/library.png)

## Running it

Python 3.9+, nothing to install. A free TMDB key is the only thing it really needs; ffmpeg,
[Ollama](https://ollama.com) and an OMDb key each add something and it works without them.

```bash
git clone https://github.com/RafatH0ssain/lazy-catalog.git && cd lazy-catalog
python3 -m lazycatalog init      # library folders and the TMDB key
python3 -m lazycatalog update    # build the catalogue
python3 -m lazycatalog serve     # the page
```

`pick something funny` chooses from what I own, and `suggest slow and bleak` recommends
films I don't, checking each one on TMDB first so it can't invent one. `--help` lists the rest.
Deletes only ever move a title into a trash folder on the same disk.

## How I run it

The library lives on a home server running Ubuntu. `python3 -m lazycatalog install` sets up systemd user
units there, so the catalogue rebuilds when a folder appears and every 30 minutes, and the page
is served on the LAN. Ollama runs gemma3:4b in Docker on its GTX 1650. All the paths, keys and
the server's address sit in `~/.config/lazy-catalog/config.json`, never in the repo.

My Mac mounts the media folder over SMB and runs its own copy of the page, so clicking a film
opens it in VLC. A show lists its episodes instead, with the one I watched last and where VLC
stopped. The Mac only reads; deletes and watched ticks go to the server.

## Testing it

```bash
python3 -m unittest discover tests/
```

372 tests, all standard library.
