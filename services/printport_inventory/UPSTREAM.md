# Native inventory engine: upstream provenance

`core/` and `migrations/` are adapted from **Spoolman** by Daniel Hultgren and
contributors, MIT License (see `LICENSE.spoolman`, which must be kept with this code).

| Item | Value |
|---|---|
| Repository | https://github.com/Donkie/Spoolman |
| Tag | v0.27.1 |
| Commit | ff8efd517b76a4b2783f29c89e9b9fbcd8cd167b |
| Alembic head | fe4970567bb3 |

## What was taken
Backend only: SQLAlchemy models, Alembic migrations, REST API v1 (vendors, filaments,
spools, weights/usage, settings, extra fields, tags/RFID/NFC incl. OpenPrintTag decoding,
scan relay, external catalog (SpoolmanDB), export, search, websockets).
**Not taken:** the web clients (`client/`, `client_v2/`), `spoolman/client.py` (SPA
serving), `spoolman/main.py` (process entry point) and `spoolman/bump.py`.

## Printport modifications
* Package imports rewritten from `spoolman.` to `services.printport_inventory.core.`.
* `migrations/env.py`: accepts an explicit URL or caller connection (marked
  "Printport modification") so migrations can target an isolated database.
* `core/`: Printport changes for correctness and safety (backup rotation and deadlines, extra-field
  encoding and locking, search, websocket fan-out, tag scans, external catalogue caching, input validation,
  log redaction). Diff against the upstream tag to see them; `migrations/versions/` is unmodified, so upstream
  schema fixes still merge cleanly. Printport's own tables are `pp_*`, created by
`schema.py`, never by changing upstream migrations.

## Updating upstream
Before replacing anything, save Printport's changes to `core/` as a patch: diff the current `core/` against the
upstream tag it came from (after the import rewrite). Then clone the new tag, rsync the same paths, re-run the
import rewrite, re-apply the two marked env.py changes and the saved `core/` patch (resolve every conflict; none of
those changes may be dropped), bump `engine.UPSTREAM_HEAD`, and run the full test suite, which covers those
changes, as well as the differential compatibility test (`tests/test_inventory_compat.py`) against genuine
Spoolman.
