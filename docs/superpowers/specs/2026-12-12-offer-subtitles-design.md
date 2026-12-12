# Offer to download missing subtitles

**Why:** a film arrives without subtitles and you only find out after pressing play. When a finished download has none, ask, and fetch them on a yes.

**Approaches:** (1) a job on the Mac that reads the catalogue and shows a native dialog: chosen, it works without the page open. (2) Ask on the library page: simpler, but only seen while it is open. (3) A push notification with buttons: works on a phone, but needs more setup and is not a window.

## Behaviour
- `offer_subtitles` (default false) turns it on. `lazy-catalog offer` runs one check; `offer --install` / `--uninstall` manage a macOS LaunchAgent that runs it every 5 minutes.
- The first run records every title already catalogued and asks about none of them.
- A later title with no embedded or sidecar subtitles gets one dialog: No / Download. One dialog per title, up to 25 files for a show.
- No is permanent. An unanswered dialog closes after 10 minutes and asks again the next day.
- After a download, one notification says what was found. Failures are not retried, because the free providers are rate limited. `lazy-catalog subs --title` remains the manual route.
- An unmounted share or an empty or unreadable catalogue means do nothing and record nothing.

**Not included:** new episodes of a show already recorded; offers on Linux.
