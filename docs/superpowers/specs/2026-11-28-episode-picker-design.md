# Episode picker for series

Why: clicking a show's poster always started S01E01. Rafat wants to pick the episode and see where he left off.

Approaches considered: (1) read VLC's own history (`recentlyPlayedMediaList` + `recentlyPlayedMedia` positions in `~/Library/Preferences/org.videolan.vlc.plist`); (2) the page remembers only what it launched. Picked (1), because it also sees episodes opened in VLC directly and knows where playback stopped. Known limits: VLC writes the plist when it quits, and it drops an item from its history once it is watched to the end (>95%), so the page also remembers, per browser, the last episode it launched and prefers that as "last watched".

Design:
- `GET /episodes?key=K` (only where playback is offered, same auth as POST): lists the show's video files read live from its folder (`scan.scan_folder`), ordered season/episode with extras last, each with VLC's stopped-at position when it has one, plus VLC's newest entry for the show as `last`.
- `POST /play` takes an optional `episode` (path relative to the title folder); it must be one of the listed files, else refused.
- The detail sheet of a playable series shows the list grouped by season instead of a play-first-episode poster; the last-watched row is marked and scrolled into view; clicking a row plays it.
- Nothing is added to the cache; the Mac never rescans the library.
