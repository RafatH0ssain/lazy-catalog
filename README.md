# lazy-catalog

Turns a local folder of films and TV into a browsable web page and Markdown catalogue. It updates automatically and uses a local LLM to recommend what to watch.

macOS, Python 3.9+, zero strict dependencies.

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
lazy-catalog delete lobster  # Moves a title to the Trash
lazy-catalog nfo             # Generates metadata for Plex/Jellyfin/Kodi
```

## Highlights

* **Browse from anywhere at home:** `lazy-catalog serve` serves the page on localhost by default; `--host` binds it to the LAN, so phones and TVs on the same network can open it. Posters link to Jellyfin, and the detail view can mark a title watched or move it to the trash folder.
* **Safe suggestions:** `lazy-suggest` verifies recommendations against TMDB to filter out hallucinations before appending them to `WATCHLIST.md`.
* **Never destructive:** Files are never moved or renamed. Deletes are a rename into a trash folder on the same disk, and `suggest-renames` only prints what it would do.
* **State tracking:** Mark a title watched from its detail view, or tick the boxes in `CONTENTS.md` (or `WATCHLIST.md`); the ticks survive regeneration.

`lazy-catalog --help` lists the rest.

## Development

Run the test suite from the repo root:

```bash
python3 -m unittest discover tests/
```

Nothing needs to be installed for that. All 299 tests use only the standard library.

This project has no required runtime dependencies. The optional extras change what the catalogue can do:

- Without TMDB or OMDb keys, it still indexes files and builds the Markdown catalogue from local filenames and technical metadata.
- A free TMDB key adds plot summaries, posters, and release years. Run `lazy-catalog init` and paste it, or set it later with `lazy-catalog key tmdb`.
- An OMDb key adds Rotten Tomatoes, Metacritic, and IMDb scores (`lazy-catalog key omdb`).
- ffmpeg adds codec, resolution, and duration details.
- Ollama powers `lazy-pick` and `lazy-suggest`; without it those commands do not run.
