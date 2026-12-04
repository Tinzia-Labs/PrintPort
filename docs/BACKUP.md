# Backup and recovery

Printport state lives in two places:

| What | Where |
|------|-------|
| Inventory, printers, slot mappings, profiles, calibration, label templates, preferences, AI results, accounts, audit history, encrypted credentials | PostgreSQL database |
| Uploaded photos, inventory engine working files, credential encryption key (`secrets/secret.key`) | `printport-data` volume (`/var/lib/printport`) |

**Back up the encryption key together with the database.** Without it, stored AI and
integration credentials cannot be decrypted, so they would have to be entered again.
Inventory data is not encrypted and does not depend on the key.

## Back up

Run these in the Compose directory. `umask 077` makes both files readable by you only, because
they contain sensitive material (the database and the credential encryption key).

```sh
umask 077
PROJECT=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')
# consistent database dump (bundled db; adapt host/user for an external server)
docker compose exec -T db pg_dump -U printport -Fc printport > printport-$(date +%F).dump
# data volume, streamed so the archive is created by you with 0600 permissions
docker run --rm -v "${PROJECT}_printport-data":/data:ro busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec \
  tar -C /data -czf - . > printport-data-$(date +%F).tgz
ls -l printport-*.dump printport-data-*.tgz      # both -rw-------
```

The helper image is pinned by digest, so the backup always runs the same, reviewed tool.

Schedule these, for example nightly. Also back up `.env` and `secrets/` from the Compose
directory, and keep copies on another machine.

## Restore

Restore into a **new, empty installation** (new volumes). The current installation and its
volumes stay untouched until you have checked the restored one, so a bad or incomplete backup
never destroys data.

```sh
# 1. a new Compose directory with the same .env and secrets/ as the backed-up installation
mkdir ../printport-restore && cp -a compose.yaml .env secrets go2rtc.yaml ../printport-restore/ 2>/dev/null
cd ../printport-restore
sed -i "/^COMPOSE_PROJECT_NAME=/d" .env && echo "COMPOSE_PROJECT_NAME=printport-restore" >> .env   # new name = new, empty volumes
# use the same PRINTPORT_IMAGE as the backup, or a newer one (a newer image migrates the data forward)

# 2. stop the old installation (keep its volumes), then start only the new, empty database
docker compose -f ../printport/compose.yaml --project-directory ../printport stop
docker compose up -d db
docker compose exec -T db sh -c 'until pg_isready -U printport; do sleep 1; done'
docker compose exec -T db pg_restore -U printport -d printport --no-owner --exit-on-error < /path/to/printport-YYYY-MM-DD.dump

# 3. fill the new, empty data volume
docker compose create printport                               # creates printport-restore_printport-data
docker run --rm -i -v printport-restore_printport-data:/data busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec \
  tar -C /data -xzf - < /path/to/printport-data-YYYY-MM-DD.tgz

# 4. start and check
docker compose up -d
```

Sign in and check inventory, printers and settings. If everything is there, the old
installation's volumes can be removed later with `docker volume rm` (after a final check);
until then you can switch back by stopping the new project and starting the old one. Both
installations publish the same port, so never run them at the same time.

## Moving to another host

Copy the Compose directory (`compose.yaml`, `.env`, `secrets/`, `go2rtc.yaml`) and both backup
files to the new host, then follow the restore steps there (steps 2–4; there is no old
installation to stop). Update `PRINTPORT_PUBLIC_URL` if the address changes.
