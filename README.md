# lazy-catalog

Turns a local folder of films and TV into a browsable web page and Markdown catalogue. It updates automatically and uses a local LLM to recommend what to watch.

macOS or Linux, Python 3.9+, zero strict dependencies.

![The library page](docs/library.png)

## Setup

```bash
git clone https://github.com/RafatH0ssain/lazy-catalog.git ~/Projects/lazy-catalog
cd ~/Projects/lazy-catalog

# Add aliases to your shell
for c in lazy-catalog lazy-pick lazy-suggest movies; do
  echo "alias $c=\"$PWD/scripts/$c\"" >> ~/.zshrc
done
source ~/.zshrc

lazy-catalog init    # Prompts for library path & free TMDB key
lazy-catalog update  # Builds the initial catalogue
lazy-catalog install # Writes systemd user units: refresh on change + every 30 min, plus the page server
```

`install` needs `sudo loginctl enable-linger $USER` once so the units run without a login session. Logs: `journalctl --user -u lazy-catalog-update -u lazy-catalog-serve`.

*Optional but recommended:* ffmpeg (tech specs: `sudo apt install ffmpeg` or `brew install ffmpeg`), [Ollama](https://ollama.com) (recommendations), `uv tool install subliminal` (subtitles). An [OMDb key](https://www.omdbapi.com/apikey.aspx) adds Rotten Tomatoes, Metacritic and IMDb scores. Replace either key later with `lazy-catalog key tmdb|omdb`.

## Usage

```bash
movies                       # Opens local web UI (Ctrl+C to stop)
lazy-pick something funny    # LLM picks from your existing library
lazy-suggest slow and bleak  # LLM suggests films you *don't* own
lazy-catalog subs --films    # Downloads missing subtitles (--series too)
lazy-catalog delete lobster  # Moves a title to the trash folder
lazy-catalog nfo             # Generates metadata for Plex/Jellyfin/Kodi
```

## Highlights

* **Browse from anywhere at home:** `lazy-catalog serve` serves the page on localhost by default; `--host` binds it to the LAN, so phones and TVs on the same network can open it. Posters link to Jellyfin, and the detail view can mark a title watched or move it to the trash folder.
* **Safe suggestions:** `lazy-suggest` verifies recommendations against TMDB to filter out hallucinations before appending them to `WATCHLIST.md`.
* **Never destructive:** Nothing is ever unlinked. Deletes are a rename into a trash folder on the same disk, and `suggest-renames` only prints what it would do.
* **State tracking:** Mark a title watched from its detail view, or tick the boxes in `CONTENTS.md` (or `WATCHLIST.md`); the ticks survive regeneration.

`lazy-catalog --help` lists the rest.

## On Linux

I run it on a headless Ubuntu box that holds the library, with films and TV in separate folders. Set them in `~/.config/lazy-catalog/config.json` (keep it `chmod 600`, the API keys live there):

```json
"library_paths": ["/srv/media/movies", "/srv/media/tv"],
"catalog_path": "/srv/media/catalog",
"trash_path": "/srv/media/.trash",
"serve_host": "0.0.0.0",
"api_token": "any long random string"
```

Then `init`, `update` and `install` as above. The trash folder has to be on the same disk as the library, or deletes are refused instead of copied. Ollama runs in Docker on the GPU; point `ollama_host` at it. On a small card like a GTX 1650, set `ollama_model` to `gemma3:4b`.

## Playing from a Mac

The server can't open VLC on my laptop, so the Mac mounts the media folder over SMB and runs its own copy of the page against the catalogue on that share. It only reads: deletes and watched ticks go to the server, which does the writing, and `update` refuses to run there. On the Mac, set `library_paths`, `catalog_path` and `trash_path` to the mounted folders, plus `remote_url` (the server's page, e.g. `http://server:8770`) and the same `api_token`. Then `movies` serves the page locally.

Clicking a film plays it in VLC. A show lists its episodes instead, with the one you watched last marked and where VLC stopped, read from VLC's own history. VLC saves that when you quit it.

![A show's episode list](docs/episodes.png)

## Development

Run the test suite from the repo root:

```bash
python3 -m unittest discover tests/
```

Nothing needs to be installed for that. All 369 tests use only the standard library.

This project has no required runtime dependencies. The optional extras change what the catalogue can do:

- Without TMDB or OMDb keys, it still indexes files and builds the Markdown catalogue from local filenames and technical metadata.
- A free TMDB key adds plot summaries, posters, and release years. Run `lazy-catalog init` and paste it, or set it later with `lazy-catalog key tmdb`.
- An OMDb key adds Rotten Tomatoes, Metacritic, and IMDb scores (`lazy-catalog key omdb`).
- ffmpeg adds codec, resolution, and duration details.
- Ollama powers `lazy-pick` and `lazy-suggest`; without it those commands do not run.
