# Debian Package Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `lazy-catalog_0.1.0_all.deb` that runs lazy-catalog as a system service, proven by lintian and an install → run → remove → purge smoke test in CI.

**Architecture:** A `debian/` directory built with debhelper 13 + dh-python/pybuild. The user and directories are declared (sysusers, tmpfiles), the units are plain files in `systemd/`, and `dh_installsystemd` writes the maintainer-script glue. A new `lazy-catalog install --system` writes the library roots into a path-unit drop-in. One bash smoke-test script checks the installed package and runs locally (OrbStack Ubuntu machine) and in GitHub Actions.

**Tech Stack:** Python ≥ 3.9 stdlib, unittest, debhelper-compat 13, dh-python, pybuild-plugin-pyproject, lintian, systemd, bash, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-10-debian-package-design.md`

**Status (2026-12-10):** all six tasks done on `debian-package`. Deviations are listed under "As built" in the spec. The smoke test's proof-of-failure tripped at check 5 (update renders the page), not check 6.

## Global Constraints

- Zero runtime Python dependencies; `requires-python = ">=3.9"` unchanged.
- Version `0.1.0` in both `pyproject.toml` and `debian/changelog`; source format `3.0 (native)`.
- Paths: config `/etc/lazy-catalog/config.json` (root:lazy-catalog 0640, conffile); state `/var/lib/lazy-catalog` (lazy-catalog:lazy-catalog 0750); units in `/usr/lib/systemd/system/`; drop-in `/etc/systemd/system/lazy-catalog-update.path.d/roots.conf`.
- System user `lazy-catalog`, nologin, home `/var/lib/lazy-catalog`; never deleted on purge.
- `dh_installsystemd --no-enable` (originally `--no-start` too; dropped after the smoke test caught units left down after reinstall).
- `lintian --fail-on error,warning` passes; every override carries a comment saying why.
- No hand-written `adduser`/`systemctl enable` in maintainer scripts.
- **Never install the package on tuf's host.** Test in an OrbStack machine or CI only.
- Rafat must be able to explain every file: comment anything whose reason isn't obvious.
- Existing user-unit `install`/`uninstall` behaviour unchanged; the existing suite stays green (`python3 -m unittest discover tests/`).

## Review Focus

1. Running `install --system` again after changing the library paths: the drop-in is replaced, not appended; the old root is no longer watched. → Task 2 test.
2. `install --system` run without sudo: a clear "run with sudo" message, exit 1, nothing written. → Task 2 test.
3. A library root in the config that doesn't exist: refused before anything is written, as the user-unit `install` does today. → Task 2 test.
4. Edited config survives `apt install --reinstall`, keeping its contents and 0640 root:lazy-catalog; a running serve unit is still active afterwards. → Task 4 smoke test.
5. `apt purge` while the units are running: they stop, the drop-in and `/var/lib/lazy-catalog` are gone, and the user remains. → Task 4 smoke test.

---

### Task 1: Ship the page template in the installed package

**Files:**
- Modify: `pyproject.toml`

**Interfaces:**
- Produces: `lazycatalog/templates/page.html` present in any built wheel or pybuild install.

- [ ] **Step 1: Show it's missing.** Run `rm -rf /tmp/lc-wheel && python3 -m pip wheel . --no-deps --no-build-isolation -w /tmp/lc-wheel && unzip -l /tmp/lc-wheel/*.whl | grep page.html`. Expected: no output (grep exits 1). If it is already there, note that in the commit message and still make the declaration explicit.
- [ ] **Step 2: Add** `[tool.setuptools.package-data]` with `lazycatalog = ["templates/*"]`.
- [ ] **Step 3: Rerun step 1's command.** Expected: one line ending in `lazycatalog/templates/page.html`. The full suite passes.
- [ ] **Step 4: Commit** `Declare the page template as package data`.

### Task 2: `install --system` / `uninstall --system`

**Files:**
- Modify: `lazycatalog/install.py`, `lazycatalog/cli.py` (the `install`/`uninstall` parsers and `cmd_install`/`cmd_uninstall`)
- Create: `tests/test_install.py`

**Interfaces:**
- Produces, in `install.py`:
  - `SYSTEM_CONFIG = Path("/etc/lazy-catalog/config.json")`
  - `SYSTEM_DROPIN = Path("/etc/systemd/system/lazy-catalog-update.path.d/roots.conf")`
  - `build_roots_dropin(roots: List[Path]) -> str`: `"[Path]\n"` plus one `PathChanged=<root>` per root, in order.
  - `install_system(roots: List[Path], dropin: Path = SYSTEM_DROPIN) -> Tuple[bool, str]`: creates the parent dir, overwrites the drop-in, then `daemon-reload`, `enable lazy-catalog-update.path`, `restart lazy-catalog-update.path`.
  - `uninstall_system(dropin: Path = SYSTEM_DROPIN) -> Tuple[bool, str]`: `disable --now lazy-catalog-update.path`, removes the drop-in and its dir if empty, `daemon-reload`. "nothing installed" if absent.
  - `_systemctl(args, user: bool = True)`: system calls pass `user=False` (no `--user`).
- CLI: `install --system` and `uninstall --system` (`store_true`). With `--system`, `os.environ.setdefault("LAZY_CATALOG_CONFIG", str(SYSTEM_CONFIG))` before `config.load()`. If `os.geteuid() != 0`, print `Run this with sudo: it writes to /etc/systemd/system.` and return 1.

- [ ] **Step 1: Write failing tests** in `tests/test_install.py` (patch `install._systemctl` to record calls and return `(0, "")`; use a temp dir for `dropin`; patch `os.geteuid` for the CLI tests):
  - `test_dropin_lists_each_root`: `build_roots_dropin([Path("/srv/media/movies"), Path("/srv/media/tv")]) == "[Path]\nPathChanged=/srv/media/movies\nPathChanged=/srv/media/tv\n"`
  - `test_install_system_writes_dropin_and_reloads`: file content equals the above; calls in order `["daemon-reload"]`, `["enable", "lazy-catalog-update.path"]`, `["restart", "lazy-catalog-update.path"]`, all with `user=False`.
  - `test_install_system_replaces_previous_roots` (Review Focus 1): install `[a, b]`, then `[c]`; the file contains only `PathChanged=<c>`.
  - `test_uninstall_system_removes_dropin`: the file and its now-empty dir are gone; `["disable", "--now", "lazy-catalog-update.path"]` was called.
  - `test_uninstall_system_when_absent`: returns `(True, "nothing installed")`.
  - `test_cli_system_requires_root` (Review Focus 2): `geteuid` → 1000; `cli.main(["install", "--system"])` returns 1, prints the sudo message, `install_system` not called.
  - `test_cli_system_refuses_missing_root` (Review Focus 3): `geteuid` → 0; a temp config whose `library_paths` names a missing dir; returns 1, `install_system` not called.
  - `test_cli_system_uses_system_config`: `geteuid` → 0, `LAZY_CATALOG_CONFIG` unset, `SYSTEM_CONFIG` patched to a temp config with two existing roots; `install_system` called with those roots.
  - `test_user_install_unchanged`: `_systemctl` calls from `install.install(...)` still carry `user=True`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_install -v`. Expected: errors on the missing names.
- [ ] **Step 3: Implement** the interfaces above. Reuse `cmd_install`'s existing root-existence check for both modes. The success output names the drop-in path and says `Logs: journalctl -u lazy-catalog-update -u lazy-catalog-serve`.
- [ ] **Step 4: Run** `python3 -m unittest discover tests/`. Expected: all pass (369 + new).
- [ ] **Step 5: Commit** `Add install --system: library roots as a path-unit drop-in`.

### Task 3: `debian/` and the system units

**Files:**
- Create: `systemd/lazy-catalog-update.service`, `systemd/lazy-catalog-update.timer`, `systemd/lazy-catalog-update.path`, `systemd/lazy-catalog-serve.service`
- Create: `debian/control`, `debian/changelog`, `debian/rules`, `debian/source/format`, `debian/copyright`, `debian/config.json`, `debian/lazy-catalog.install`, `debian/lazy-catalog.sysusers`, `debian/lazy-catalog.tmpfiles`, `debian/lazy-catalog.postrm`, `debian/README.Debian`

**Interfaces:**
- Produces: `dpkg-buildpackage -us -uc -b` → `../lazy-catalog_0.1.0_all.deb`.

Values the spec pins:
- Units: every service has `User=lazy-catalog`, `Group=lazy-catalog`, `Environment=LAZY_CATALOG_CONFIG=/etc/lazy-catalog/config.json`. Update: `Type=oneshot`, `ExecStart=/usr/bin/lazy-catalog update --quiet`, `Nice=10`, `IOSchedulingClass=idle`. Timer: `OnBootSec=5min`, `OnUnitActiveSec=30min`, `WantedBy=timers.target`. Serve: `ExecStart=/usr/bin/lazy-catalog serve --no-open`, `Restart=on-failure`, `RestartSec=5`, `After=network-online.target`, `WantedBy=multi-user.target`. **Path unit:** `PathChanged=/etc/lazy-catalog/config.json`, `Unit=lazy-catalog-update.service`, `WantedBy=paths.target`. (Correction to the spec: systemd refuses a path unit with no path, so the shipped unit watches the config file; the drop-in from Task 2 adds the library roots.) No sandboxing directives (spec non-goal).
- `control`: Source/Package `lazy-catalog`, `Section: utils`, `Priority: optional`, `Architecture: all`, `Build-Depends: debhelper-compat (= 13), dh-python, python3-all, python3-setuptools, pybuild-plugin-pyproject`, `Depends: ${python3:Depends}, ${misc:Depends}`, `Recommends: ffmpeg`, `Rules-Requires-Root: no`, `Homepage:` the GitHub URL.
- `rules`: `dh $@ --with python3 --buildsystem=pybuild`; `override_dh_installsystemd: dh_installsystemd --no-enable --no-start`; `PYBUILD_BEFORE_TEST=cp -r {dir}/tests {build_dir}` and `PYBUILD_AFTER_TEST=rm -rf {build_dir}/tests` so `dh_auto_test` runs the real suite.
- `config.json`: `config.example.json` with `"catalog_path": "/var/lib/lazy-catalog"` and `"library_paths": ["/srv/media"]`; installed to `etc/lazy-catalog/` (that makes it a conffile automatically).
- `.install`: `systemd/* usr/lib/systemd/system/` and `debian/config.json etc/lazy-catalog/`.
- `sysusers`: `u lazy-catalog - "lazy-catalog service" /var/lib/lazy-catalog /usr/sbin/nologin`.
- `tmpfiles`: `d /var/lib/lazy-catalog 0750 lazy-catalog lazy-catalog -` and `z /etc/lazy-catalog/config.json 0640 root lazy-catalog -`.
- `postrm`: on `purge`, `rm -rf /var/lib/lazy-catalog /etc/systemd/system/lazy-catalog-update.path.d`; keep `#DEBHELPER#`; `set -e`. A comment says why the user is kept.
- `README.Debian`: setup in order: edit the config → `systemctl enable --now lazy-catalog-update.timer lazy-catalog-serve.service` → `sudo lazy-catalog install --system`.

- [ ] **Step 1: Bring up a test machine** (Mac): start OrbStack, `orb create ubuntu:26.04 lc-test` (if 26.04 isn't offered, use the newest Ubuntu and note it). Inside it: `sudo apt-get install -y build-essential devscripts debhelper dh-python python3-all python3-setuptools pybuild-plugin-pyproject lintian ffmpeg`. Expected: `systemctl is-system-running` prints `running` or `degraded`.
- [ ] **Step 2: Write the units and `debian/` files** above.
- [ ] **Step 3: Build** in `lc-test`, from a clean copy of the repo: `dpkg-buildpackage -us -uc -b`. Expected: exits 0, and the build log shows the unittest suite ran with `OK`.
- [ ] **Step 4: Lint:** `lintian --fail-on error,warning ../lazy-catalog_0.1.0_all.deb`. Expected: exit 0. Fix the cause before reaching for an override.
- [ ] **Step 5: Inspect:** `dpkg-deb -c` lists `page.html`, the four units under `usr/lib/systemd/system/` and `etc/lazy-catalog/config.json`; `dpkg-deb -e` → `postinst` contains the sysusers, tmpfiles and systemd snippets; `conffiles` lists the config. `systemd-analyze verify systemd/*` reports no errors.
- [ ] **Step 6: Commit** `Package lazy-catalog as a .deb with system units`.

### Task 4: Smoke test

**Files:**
- Create: `scripts/deb-smoke-test` (bash, `#!/usr/bin/env bash`, `set -euo pipefail`, executable, shellcheck-clean)

**Interfaces:**
- Consumes: a `.deb` path (`$1`); must run as root on a host with running systemd.
- Produces: exit 0 if every check passes; on failure, prints which check failed and dumps `journalctl -u 'lazy-catalog*' --no-pager -n 50`.

Checks, in order, each a small named function that prints `ok - <name>`:
1. `apt-get install -y "$1"` succeeds.
2. `getent passwd lazy-catalog`: UID < 1000, shell `/usr/sbin/nologin`.
3. `stat -c '%U:%G %a'`: config is `root:lazy-catalog 640`; `/var/lib/lazy-catalog` is `lazy-catalog:lazy-catalog 750`.
4. No unit is active right after install (`--no-start`).
5. Fixture library at `/srv/lc-fixture` with `Heat (1995)/Heat (1995).mkv` and `Alien (1979)/Alien (1979).mkv` (empty files), owned by lazy-catalog. Point the config's `library_paths` at it with `python3 -c` (json in, json out). Run `systemctl start lazy-catalog-update.service`. It succeeds, and `/var/lib/lazy-catalog/CONTENTS.md` mentions `Heat`.
6. `lazy-catalog install --system` then `systemctl enable --now lazy-catalog-serve.service`. `curl -fsS http://127.0.0.1:8770/` within 15 s returns HTML containing `<html` (catches a missing template).
7. Instant refresh: `mkdir "/srv/lc-fixture/Arrival (2016)"` plus an empty `.mkv` inside. Within 60 s, `CONTENTS.md` mentions `Arrival`. Note: PathChanged fires on folder add (spec).
8. Review Focus 4: append a marker key to the config, run `apt-get install --reinstall -y "$1"`. The marker is still there, mode/owner still `root:lazy-catalog 640`, and the serve unit is still `active`.
9. `apt-get remove -y lazy-catalog`: serve inactive; config still present.
10. Review Focus 5: reinstall, start serve, then `apt-get purge -y lazy-catalog`. The config, `/var/lib/lazy-catalog` and the drop-in dir are gone; `getent passwd lazy-catalog` still succeeds.

- [ ] **Step 1: Write the script.** In `lc-test`, run it against the Task 3 `.deb`. Expected: ten `ok -` lines, exit 0.
- [ ] **Step 2: Prove it can fail.** Temporarily revert Task 1's `package-data`, rebuild, rerun. Expected: check 6 fails and the journal is printed. Restore it.
- [ ] **Step 3:** `shellcheck scripts/deb-smoke-test`. Expected: no output.
- [ ] **Step 4: Commit** `Add the .deb smoke test`.

### Task 5: CI

**Files:**
- Create: `.github/workflows/deb.yml`

Jobs (triggers: push, pull_request, tags `v*`):
1. `build`: `runs-on: ubuntu-latest`, `container: ubuntu:26.04`. Install the Task 3 build deps, `dpkg-buildpackage -us -uc -b`, `lintian --fail-on error,warning`, upload the `.deb` with `actions/upload-artifact@v4`.
2. `smoke`: `needs: build`, `runs-on: ubuntu-24.04` (a VM with real systemd). Download the artifact, `sudo apt-get update`, `sudo scripts/deb-smoke-test ./lazy-catalog_*.deb`. **If** apt refuses the 26.04-built package on 24.04 (dependency versions), switch to `runs-on: ubuntu-26.04` if GitHub offers it; otherwise build a second `.deb` natively on the 24.04 runner for the smoke job. Record which in a comment.
3. `release`: `if: startsWith(github.ref, 'refs/tags/v')`, `needs: [build, smoke]`, `permissions: contents: write`. Run `gh release create "$GITHUB_REF_NAME" lazy-catalog_*.deb --generate-notes` with `GH_TOKEN: ${{ github.token }}`.

- [ ] **Step 1: Write the workflow.** Push the `debian-package` branch (Rafat's go needed: first push of this branch).
- [ ] **Step 2: Check:** `gh run watch` on the push. Expected: `build` and `smoke` are green; the smoke log shows ten `ok -` lines.
- [ ] **Step 3: Commit** `CI: build, lint and smoke-test the .deb`.

### Task 6: Docs and tuf migration guide

**Files:**
- Modify: `README.md` (a short "Debian/Ubuntu" section linking `debian/README.Debian`)
- Create: `docs/debian-migration.md`

Migration steps, each one command Rafat runs and can explain, plus a check after each:
1. Record the current state: `systemctl --user list-units 'lazy-catalog*'`, the config, the `.lazy/` location.
2. `lazy-catalog uninstall` (user units off), then `loginctl disable-linger rafat` only if `loginctl show-user rafat` shows no other user units relying on it.
3. `sudo apt install ./lazy-catalog_0.1.0_all.deb`.
4. Merge the old config into `/etc/lazy-catalog/config.json` (keys, roots, serve_host), keep `catalog_path` `/var/lib/lazy-catalog`, and move the old `.lazy/` there with `chown -R lazy-catalog:`.
5. Library write access with a default ACL (additive, so Jellyfin uid 1000 and qBittorrent keep their access): `sudo setfacl -R -m u:lazy-catalog:rwX -m d:u:lazy-catalog:rwX /srv/media/movies /srv/media/tv`, and the same for the trash dir. Check: `sudo -u lazy-catalog test -w /srv/media/tv && echo ok`.
6. Enable: `systemctl enable --now lazy-catalog-update.timer lazy-catalog-serve.service`, then `sudo lazy-catalog install --system`. Check :8770 from the Mac, the Mac client via `remote_url`, and a test delete landing in the trash.
7. Rollback: `sudo apt purge lazy-catalog`, `sudo setfacl -R -x u:lazy-catalog -x d:u:lazy-catalog …`, `lazy-catalog install`, `loginctl enable-linger rafat`.

- [ ] **Step 1: Write both docs.**
- [ ] **Step 2: Dry-run steps 3–6** in `lc-test` with the fixture library. Expected: each check passes.
- [ ] **Step 3: Commit** `Docs: Debian install and the tuf migration`.
