# Moving tuf to the Debian package

This replaces the systemd **user** units on tuf with the packaged system service.
Run one command at a time, as `rafat` on tuf, and do the check before moving on.
Stop if a check fails.

Keep `~/.config/lazy-catalog/config.json` where it is: rollback needs it. The old
`.lazy/` state is moved to `/var/lib/lazy-catalog` and a purge deletes it; that is
only cache and posters, and it rebuilds.

The `.deb` comes from the GitHub release, or build it in the repo with
`dpkg-buildpackage -us -uc -b`.

## 1. Record the current state

```bash
lazy-catalog status
```

Check the output and write down the `library`, `catalog` and `config` lines.
The state directory is `<catalog>/.lazy`.

Then confirm the user units are the ones running:

```bash
systemctl --user list-units 'lazy-catalog*'
```

Expect `lazy-catalog-update.path`, `lazy-catalog-update.timer` and
`lazy-catalog-serve.service`, all active.

## 2. Stop the user units

```bash
lazy-catalog uninstall
```

Check they are gone:

```bash
systemctl --user list-units 'lazy-catalog*'
```

Expect `0 loaded units listed`, and the page on :8770 stops answering.

Linger is only for the old user units. If no other `--user` services need it,
disable it:

```bash
loginctl disable-linger rafat
```

Check:

```bash
loginctl show-user rafat -p Linger
```

Expect `Linger=no`. Skip both linger commands if something else depends on it.

## 3. Install the package

```bash
sudo apt install ./lazy-catalog_0.1.0_all.deb
```

Nothing starts: the units are installed disabled (`--no-enable`) because there is no
library configured yet.

Check the service user exists with no shell:

```bash
getent passwd lazy-catalog
```

Expect a UID below 1000 and `/usr/sbin/nologin` at the end of the line.

## 4. Move the config and the state

Open the packaged config and copy in the values from the old one: the API keys,
`library_paths`, `serve_host`, `serve_port`, `remote_url` and the Ollama settings.
Set `"trash_path": "/srv/media/.trash"` (step 5 says why). Set `"catalog_path": "/var/lib/lazy-catalog"`.

```bash
sudoedit /etc/lazy-catalog/config.json
```

Check it is valid JSON and still `root:lazy-catalog 640`:

```bash
sudo python3 -m json.tool /etc/lazy-catalog/config.json >/dev/null && sudo stat -c '%U:%G %a' /etc/lazy-catalog/config.json
```

Expect `root:lazy-catalog 640`.

Move the old state directory, replacing `<old catalog>` with the `catalog` line
from step 1:

```bash
sudo mv <old catalog>/.lazy /var/lib/lazy-catalog/
```

Then give it to the service user:

```bash
sudo chown -R lazy-catalog: /var/lib/lazy-catalog
```

Check:

```bash
sudo stat -c '%U:%G %a' /var/lib/lazy-catalog/.lazy
```

Expect `lazy-catalog:lazy-catalog 750`.

## 5. Give the service write access to the library

Deletes move a title to the trash, so the service user needs write access. A
default ACL applies to files created later; existing access for Jellyfin and
qBittorrent is unchanged because ACLs are additive.

```bash
sudo setfacl -R -m u:lazy-catalog:rwX -m d:u:lazy-catalog:rwX /srv/media/movies /srv/media/tv
```

The trash must be on the same disk as the library: a delete is a rename, and
`trash.py` refuses to move across filesystems. `/var/lib` is on the root volume
and `/srv` is its own, so the packaged default (`/var/lib/lazy-catalog/.trash`)
would refuse every delete on tuf. Make sure step 4 set
`"trash_path": "/srv/media/.trash"`, and give the service the same access there:

```bash
sudo setfacl -R -m u:lazy-catalog:rwX -m d:u:lazy-catalog:rwX /srv/media/.trash
```

If `setfacl` complains about regular files, that is only the default-ACL part;
directories still get it.

Check the service user can write:

```bash
sudo -u lazy-catalog touch /srv/media/tv/.probe && sudo rm /srv/media/tv/.probe && echo ok
```

Expect `ok`. Repeat with `/srv/media/movies` and `/srv/media/.trash`. (Not
`test -w`: on Ubuntu 26.04 `/usr/bin/test` is the Rust coreutils and, as of
26.04.1, reports no write access from the mode bits even when the ACL grants it.
A real write is the honest check.)

## 6. Enable the system units

```bash
sudo systemctl enable --now lazy-catalog-update.timer lazy-catalog-serve.service
```

Check both are running:

```bash
systemctl is-active lazy-catalog-update.timer lazy-catalog-serve.service
```

Expect `active` twice.

Now write the library roots into the path unit. This also enables
`lazy-catalog-update.path`:

```bash
sudo lazy-catalog install --system
```

Check the path unit is running and the drop-in lists your roots:

```bash
systemctl is-active lazy-catalog-update.path && systemctl cat lazy-catalog-update.path
```

Expect `active`, then `PathChanged=` lines for `library_paths`.

From the Mac, open `http://tuf:8770` (or the `serve_host` you kept) and check the
Mac client still reads `remote_url`. Add a test title and delete it from the
page; it should appear in `/srv/media/.trash`.

If the page does not load from the Mac, `serve_host` is still set to localhost;
set it to the address the Mac already uses.

## 7. Rollback

This returns tuf to the user units. The old config is still in
`~/.config/lazy-catalog/config.json`; the moved `.lazy/` is gone and will rebuild.

Purge the package:

```bash
sudo apt purge lazy-catalog
```

Check the units and config are gone, but the user remains:

```bash
test ! -e /etc/lazy-catalog/config.json && getent passwd lazy-catalog
```

Expect no output from the first part and a passwd line from `getent`.

Remove the ACLs:

```bash
sudo setfacl -R -x u:lazy-catalog -x d:u:lazy-catalog /srv/media/movies /srv/media/tv /srv/media/.trash
```

Check no `lazy-catalog` entry is left:

```bash
getfacl /srv/media/tv | grep lazy-catalog
```

Expect no output.

Restore the user units from the repo checkout. The `lazy-catalog` command is gone
after the purge:

```bash
./scripts/lazy-catalog install
```

Check the three user units are active:

```bash
systemctl --user list-units 'lazy-catalog*'
```

Re-enable linger:

```bash
loginctl enable-linger rafat
```

Check:

```bash
loginctl show-user rafat -p Linger
```

Expect `Linger=yes`.
