# Printport native inventory

Printport's own inventory engine: the Spoolman-compatible data model and `/api/v1`
REST API (adapted from Spoolman v0.27.1, see UPSTREAM.md) plus Printport extensions.

* `schema.py`: `pp_*` extension tables (barcodes, product specs, images, printers,
  feeders, slots and assignments, profiles and versions, calibration, labels, print jobs,
  usage events, AI results, integrations, encrypted secrets, settings, preferences,
  API tokens, audit, authority).
* `engine.py`: schema upgrade (upstream Alembic, then pp migrations) and the
  single-writer **authority** (`shadow` read-only copy, `printport` = record, `retired`).
* `migrate.py`: repeatable Spoolman → Printport copy with consistent snapshot, ID and
  sequence preservation, and field-level reconciliation in one transaction.
* `accounting.py`: transactional usage events with unique ids (automatic deductions
  stay proposed-only until separately approved).
* `app.py`: mounts `/api/v1` with the single-writer guard.

## Migrating from Spoolman
Printport can import an existing Spoolman database (`migrate copy`, then `migrate reconcile` and
`migrate authority --mode printport`). Stop Spoolman before the final import so that only one application
writes inventory. Optionally, Printport can answer Spoolman-style QR links (`/spool/show/<id>`) and the
token-protected `/api/v1` API for existing tools. See `docs/INSTALL.md` ("Moving from Spoolman").

## Rollback
1. `migrate authority --mode retired` (Printport refuses inventory writes from then on: the Spoolman-compatible API, usage and research values. Printport-only records such as profiles and product specifications are not covered yet; see ROADMAP.md).
2. Export Printport changes since cutover: `pp_audit`, applied `pp_usage_event`, and rows
   with id greater than the cutover maxima or changed since (`spool.last_used`, audit targets).
3. Redeploy the previous Printport compose (no 7912 listener), apply the exported changes to
   the `spoolman` database (or restore `spoolman-final-<ts>.dump` if nothing changed),
   reconcile, then `docker start spoolman`.
The `spoolman` database and container are kept untouched for this purpose.
