# Migrations

These are the upstream Spoolman schema migrations (see `../UPSTREAM.md`). Printport runs them automatically at
startup through `services/printport_inventory/engine.py`, against SQLite or PostgreSQL.

Do not add Printport tables or columns here: Printport's own tables (`pp_*`) are created by
`services/printport_inventory/schema.py`. The files under `versions/` stay identical to the upstream tag so
upstream schema changes can be merged; when updating upstream, copy the new migration files and bump
`engine.UPSTREAM_HEAD`, as `../UPSTREAM.md` describes.
