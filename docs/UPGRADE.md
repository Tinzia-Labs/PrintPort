# Upgrading Printport

## Releases and channels

Versions follow semantic versioning: `MAJOR.MINOR.PATCH`, with pre-releases such as
`1.2.0-beta.1`. There are exactly two channels:

| Channel | Tags | Meant for |
|---------|------|-----------|
| Stable  | `X.Y.Z`, `X.Y`, `X`, `stable` | everyone |
| Beta    | `X.Y.Z-beta.N`, `beta`        | testing upcoming releases |

Every release publishes an immutable version tag and its image digest. `stable`, `beta`,
`X.Y` and `X` are moving pointers; `beta` also moves to a stable release when that is the newest. There is no
`latest` tag: always choose a version.

Settings → Updates shows:

- the installed version, build commit and release channel
- the newest release on that channel, with its release notes
- the update status and database schema version

This needs `PRINTPORT_RELEASE_FEED_URL`, an HTTPS release feed you trust.

**Printport never updates itself and has no access to Docker.** Updates are applied by
your deployment: Compose or another mechanism you authorize.

## Upgrade

1. Back up first ([BACKUP.md](BACKUP.md)): a database dump and the data volume.
2. Point `PRINTPORT_IMAGE` at the new version, preferably `:X.Y.Z@sha256:<digest>`.
3. Run `docker compose pull printport && docker compose up -d printport`.
4. Watch `docker compose ps` until the service is healthy. `GET /readyz` reports the new
   version.

Database migrations run automatically when the new version starts. If a migration fails,
it is rolled back in the same transaction and the application reports not ready. The
previous image still works.

## Version notes

**0.9.0-beta.5: summary.** Upgrading from 0.9.0-beta.4 needs no action beyond the usual steps and changes no stored
data. The database schema is the same, so going back to 0.9.0-beta.4 is image-only. Besides the two notes below:

- The Live page no longer draws the nozzle temperature and print progress on the printer photo. Both are still shown
  beside it.
- The Python packages are updated, among them cbor2 6, SQLAlchemy 2.1 and Uvicorn 0.58. The Printport Sign-in app is
  built with Go 1.27.
- `deploy/compose.yaml` pins a newer build of the same `postgres:16.16-trixie` image. An existing installation keeps
  its own copy of that file. To update the bundled database too, copy the new `image:` line of the `db` service into
  it, then run `docker compose pull db && docker compose up -d db`. Printport is briefly unavailable meanwhile.

**0.9.0-beta.5: the optional camera relay uses Alpine Linux 3.25.** This also moves its FFmpeg from 8.0 to 9.1. The
go2rtc version and its checksum-verified download are unchanged. Releases up to 0.9.0-beta.4 use Alpine Linux 3.23.
If you use the relay, set `PRINTPORT_CAMERA_IMAGE` to the new version as well, then run
`docker compose pull camera && docker compose up -d camera`.

**0.9.0-beta.5: API availability after a failed start.** After Printport records an inventory startup
failure, HTTP requests carrying an Authorization header to `/api/v1/...` or
`/api/printport/v1/...` on the main listener return `503` with the fixed body
`{"message":"Native inventory is unavailable"}`, regardless of token validity.
The Spoolman-compatible listener on port 7912 forwards this behavior for
`/api/v1/...` only when the Authorization header starts with `Bearer ppt_`;
other or missing token formats receive its existing `401` moved response. On a
healthy instance, an unknown or out-of-scope `ppt_` token continues to receive
`401`. `/readyz` also returns `503` for any recorded startup failure, including
an exception with an empty message. A successful restart clears the recorded
failure and restores normal responses. `/healthz` remains process liveness only.

During an upgrade or restart, a transient `503` from inventory API probes is
expected. Wait for `/readyz` to return `200` before considering the application
ready. If it remains `503`, inspect the application logs, correct the startup
failure, and restart successfully; rotating API tokens does not clear it.

**0.9.0-beta.4: manufacturer photos.** Printport bundles product photos of more Creality and Bambu Lab models. A
printer set to *Automatic* shows the photo of its model, if there is one and you have not uploaded your own; choose
*Illustration* to keep the drawing.
Going back to 0.9.0-beta.3 is image-only (same schema). A device for which you chose one of the new photos then shows
another matching photo or the illustration; set it to *Automatic* to clear that choice.

**0.9.0-beta.3: the Printers page uses the same pictures as Live.** The printer list, the printer page and each
filament system show the picture chosen for that device, so a picture chosen on one page appears on every page. A
bundled photo shows its author and licence wherever it appears. A Creality CFS draws its four internal spools, and
its external spool holder (`SP`) is shown as a separate unit. The printer list counts internal and external slots
separately. Both pages name each filament system by its stored feeder number and list its slots in physical order,
also while the printer reports only part of them. Pictures can now be chosen for declared feeders, the AMS HT and the
Bambu external spool. Upgrading needs no action and changes no stored data, except for the CFS spool holder below.

Slot positions on a photo:

- They can be placed only while the printer reports every slot of the unit and the unit has its full number of
  slots (for example four for an AMS or a CFS). Happy Hare gates and declared feeders count as complete as listed.
  For BoxTurtle (AFC) and other units of unknown size, placing positions is not offered.
- Saved positions are drawn only when there is exactly one per slot shown, or, with a complete report, for the first
  slots of a partial placement. Otherwise the slots are listed under the photo, so a filament is never drawn on
  another slot's position.

The CFS spool holder (`SP`) now has a fixed number (240 + its CFS box number) on both pages:

- A bundled picture or the illustration chosen for it under 0.9.0-beta.2 has to be chosen again.
- An own photo has to be uploaded again, and its slot position placed again. Choosing it again is not enough, because
  the photo record stays under the old number. Uploading the same file reuses the stored file.
- The old record stays in the library of 64 devices with their own picture until it is removed.
  `PUT /api/hardware/images/unit:<printer>:<old number>` with `{"source": "auto"}`, then
  `DELETE /api/hardware/images/unit:<printer>:<old number>/photo`, frees its place. The old number was the
  highest enclosure number + 1, usually `1`.

**Rollback from 0.9.0-beta.3 to 0.9.0-beta.2** is image-only (same schema). Pictures chosen under beta.3 for a
declared feeder, an AMS HT, a CFS spool holder or the Bambu external spool are stored under three-digit numbers.
0.9.0-beta.2 does not show them and cannot change or remove them, but they still count towards the 64 devices. Before
rolling back, open each of those devices, choose **Remove your photo** if it has one, then **Automatic**: the record
is deleted. Pictures of printers and of enclosures 0-99 work under both versions.

**0.9.0-beta.2: your own hardware photos.** A photo you upload for a printer or filament unit is kept with that
device whatever picture you choose later. Its file and its record stay on this installation, and the record carries
the fields 0.9.0-beta.1 reads. After an image-only rollback to 0.9.0-beta.1 (same schema, see Rollback), a device
still set to *Your photo* shows its photo. A device set to another picture does not show the photo under
0.9.0-beta.1, and choosing *Automatic*, a bundled picture or the illustration there removes the photo reference.
To restore it, upload the photo again for that device under 0.9.0-beta.1; the stored file is reused. Upgrading to
0.9.0-beta.2 needs no action: existing photo records are read as they are and are rewritten when you next change
that device's picture.
Beta.2 adds **Remove your photo** to the picture dialog. Removing it frees the device's place in the library of 64
devices with their own picture, except for a device with a bundled picture or the illustration, which keeps its place
until it is set to *Automatic*. A device set to *Automatic* keeps its place while its photo stays attached. Photos
are never sent to AI identification. See [HARDWARE-IMAGES](HARDWARE-IMAGES.md).

**0.9.0-beta.1 and later: a ChatGPT plan is personal.** A connection made with an earlier version has no
recorded owner, so it is not used after the upgrade. The person whose plan it is reconnects it once: Settings →
AI providers → Continue with ChatGPT. In no-login mode they first choose **Sign in as yourself**, which needs a
local account (`printport-admin create-admin <name>`). Other providers are unaffected. See
[CHATGPT-SIGNIN](CHATGPT-SIGNIN.md).

**0.9.0-beta.1: chamber light.** Printport stays read-only towards printers, with one opt-in exception: switching
a printer's chamber light. It is off until an administrator turns on **Light control** for that printer (Settings →
Printers); no other printer command, RFID write or automatic deduction is sent.

**0.9.0-beta.1: one Printport process per database.** Run a single Printport container against a database. Locks
that serialize first-time setup and extra-field definitions work within that process; several Printport processes
sharing one database are not supported.

**0.9.0-beta.1: application data moves into PostgreSQL.** With PostgreSQL configured, the SQLite store Printport
opened (`PRINT_DB_PATH`, else `<PRINTPORT_DATA_DIR>/db/printport.sqlite3`) is imported once on start: printers,
label templates and history, AI results, integrations, settings, preferences, secrets and the audit log. The
SQLite file is then left as an archive. An empty store (as a fresh installation creates) is not imported and does
not count as the one import, so placing an existing store at that path later still imports it on the next start.

**0.9.0-beta.1: images.** The application image is now based on Alpine Linux (smaller; the scan status at release
is in [VULNERABILITIES](VULNERABILITIES.md)); data, settings and credentials are unchanged and the container user stays
10002:10002. The optional camera relay is now `ghcr.io/tinzia-labs/printport-camera` (the same go2rtc version
with a current FFmpeg) and runs as an unprivileged user (10003); set `PRINTPORT_CAMERA_IMAGE` if your `.env`
predates it. Your `go2rtc.yaml` stays as is but must be readable by that user: `chmod 644 go2rtc.yaml`, or
`chgrp 10003 go2rtc.yaml && chmod 640 go2rtc.yaml` if it contains camera passwords.
The bundled database moves to PostgreSQL 16.16 on Debian 13. Installations created from a 0.9.0 development
package (PostgreSQL 16 on Debian 12) keep working, but after switching the database image run
`docker compose exec db psql -U printport -d printport -c 'REINDEX DATABASE printport' -c 'ALTER DATABASE printport REFRESH COLLATION VERSION'`
once, because the operating system's collation rules changed.

## Rollback

Each database records two numbers:

- its schema version
- `compatible_from`: the oldest application schema that still works on it

Settings → Updates shows both, as "schema N (rollback to M)".

- **Within the window** (older image schema ≥ `compatible_from`): set the previous
  `PRINTPORT_IMAGE` and run `docker compose up -d printport`. Additive migrations, which
  are the norm, keep the window open.
- **Outside the window:** the older image refuses to start, rather than corrupting data.
  Restore the backup taken before the upgrade, then start the older image.

Release notes call out any release that narrows the rollback window.

Images from before schema 3 do not read `compatible_from`. Rolling back from schema 3 to
such an image needs the pre-upgrade backup.
