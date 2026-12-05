# Installing Printport

Printport is a self-hosted application for 3D-printing filament inventory, printer monitoring,
labels, filament profiles and AI-assisted product import. It runs as a Docker Compose stack:

| Service     | Image                                | Required | Purpose |
|-------------|--------------------------------------|----------|---------|
| `printport` | `ghcr.io/tinzia-labs/printport`      | yes      | application: inventory engine, printer adapters, REST APIs, UI |
| `db`        | `postgres:16.16-trixie` (pinned digest) | profile `db` | database. Leave it out to use your own PostgreSQL 14+ |
| `camera`    | `ghcr.io/tinzia-labs/printport-camera` (go2rtc + FFmpeg, same version as Printport) | profile `camera` | optional camera relay |

A new installation needs no printer, Spoolman or AI provider. Add each later
from Settings.

Requirements: Docker Engine 24+ with Compose v2.20+, about 1 GiB RAM for the bundled
database plus application, and linux/amd64 or linux/arm64.

## 1. Prepare

```sh
mkdir printport && cd printport
# copy compose.yaml, env.example, go2rtc.example.yaml and install.sh from deploy/
./install.sh
```

`install.sh` never overwrites existing files. It creates:

- `.env` from `env.example`. Set `PRINTPORT_PUBLIC_URL` to the exact address you will open,
  such as `http://printport.local:8080` or `https://print.example.com`.
- `secrets/db_password`, a random database password. The directory is 0700. The file is
  world-readable so the non-root containers can read it.
- `go2rtc.yaml`, used only if you enable the camera.

Pin the image for reproducible installs:
`PRINTPORT_IMAGE=ghcr.io/tinzia-labs/printport:<version>@sha256:<digest>`. The digest is
published with each release.

## 2. Start

```sh
docker compose up -d
docker compose ps          # printport becomes "healthy" once the database is ready
```

Database migrations run automatically at start.

## 3. Create the administrator

While no account exists, Printport writes a one-time setup code into its data volume. The
code is never logged.

```sh
docker compose exec printport cat /var/lib/printport/secrets/setup-code
```

Open `PRINTPORT_PUBLIC_URL`. You are sent to **Set up Printport**. Enter the code, a user
name and a password of at least 12 characters. The code is deleted once it has been used.

Alternative without the browser:

```sh
docker compose exec -it printport printport-admin create-admin admin
```

Sign-in protection:

- Passwords are stored as scrypt hashes, and sessions only as SHA-256 digests.
- Cookies are `HttpOnly` and `SameSite=Strict`. They are also `Secure` when the public URL
  is HTTPS.
- Five failed attempts lock that user and address for 15 minutes.
- Every change must come from the configured origin.

To reset a password: `docker compose exec -it printport printport-admin reset-password admin`.

## 4. Add printers, camera and AI (optional)

- **Printers:** Settings → Printers → Add printer. Enter the printer's address (Moonraker,
  usually port 7125). Detection and monitoring are read-only: Printport never sends
  commands, changes printer settings or programs RFID tags.
  - Supported: Creality K2 with CFS, and any Klipper/Moonraker printer.
  - Planned: Bambu Lab, PrusaLink and OctoPrint. These are shown as not yet available.
- **Camera:**
  1. Edit `go2rtc.yaml`. It must stay readable by the relay's unprivileged user (install.sh creates it with mode
     644; if you add camera passwords, use `chgrp 10003 go2rtc.yaml && chmod 640 go2rtc.yaml`).
  2. Set `COMPOSE_PROFILES=db,camera` and `PRINTPORT_CAMERA_RELAY_URL=http://camera:1984`.
  3. Run `docker compose up -d`.

  The relay is not published to the network; only signed-in users see the stream, through
  Printport.
- **AI providers:** Settings → AI providers. Ollama, the OpenAI API or any OpenAI-compatible
  endpoint. API keys are encrypted with the key in `/var/lib/printport/secrets/secret.key`,
  which is created on first start, and are never shown again. AI runs only when you ask.

## Existing Spoolman

Stop Spoolman, or every program that writes to it, then import into the **empty** new
installation. The Spoolman database is only read. Spool IDs are preserved, so existing
`web+spoolman:s-<id>` QR labels keep working.

```sh
docker compose exec -T printport printport-admin import-spoolman \
  --source postgresql://spoolman@spoolman-db-host:5432/spoolman --source-password-stdin < spoolman-db-password
# or a SQLite Spoolman: --source sqlite:////path/visible/in/the/container/spoolman.db
docker compose restart printport
```

The import is checked field by field. Any difference leaves Printport read-only and reports
the mismatch. An installation that already holds inventory is never overwritten.

If an import stops after copying (for example the field-by-field check failed or the container was restarted),
the copy stays read-only (shadow). Fix the cause, keep Spoolman stopped, and run the same command again with
`--resync`: it refreshes only that read-only copy, checks it again and then makes Printport the inventory of
record. `printport-admin status` shows `"inventory_authority": "shadow"` while this is pending.

Spoolman clients can keep working against Printport's Spoolman-compatible API:

1. Set `PRINTPORT_SPOOLMAN_COMPAT_PORT=7912` and publish that port.
2. Create a scoped API token in Settings.
3. Configure the client with that token.

Consumption reported through this API is recorded as a proposal, not deducted, unless the
token has the `usage:manual` scope.

## Reverse proxy and HTTPS

Publish on localhost (`PRINTPORT_BIND_ADDRESS=127.0.0.1`) and proxy to it. Set:

- `PRINTPORT_PUBLIC_URL=https://print.example.com`
- `PRINTPORT_TRUSTED_PROXIES=<proxy IP>`, so login throttling sees real client addresses.

Only the application port needs proxying.

## Sign-in modes

`PRINTPORT_AUTH` selects how the web page is protected:

| Mode | Web page | Use it when |
|---|---|---|
| `local` (default) | Printport accounts, optional TOTP two-factor and recovery codes | The address can be reached by people you do not fully trust |
| `authentik` | Authentik forward-auth, administrator group required | You already run Authentik |
| `none` | Opens directly, without accounts (like Spoolman) | Only trusted home networks can reach it |

Every mode keeps the same service security:
- scoped API tokens for external tools;
- encrypted stored credentials, which the API never returns;
- the browser origin and CSRF checks;
- the printer command limits.

### No-login mode (`PRINTPORT_AUTH=none`)

```
PRINTPORT_AUTH=none
PRINTPORT_PUBLIC_URL=https://print.example.com        # required: the exact address browsers use
PRINTPORT_TRUSTED_PROXIES=<proxy IP>                  # when behind a reverse proxy
PRINTPORT_ALLOWED_NETWORKS=192.168.10.0/24,100.64.0.0/10   # optional; the default is shown below
```

**Network boundary.** Printport serves the page, its API, camera and AI features only to browsers on
`PRINTPORT_ALLOWED_NETWORKS`. The default is loopback, the private LAN ranges and Tailscale
(`100.64.0.0/10`, `fc00::/7`). Any other address gets 403.

**Host check.** Only the host name in `PRINTPORT_PUBLIC_URL` (plus `PRINTPORT_ALLOWED_HOSTS`) is accepted, which
blocks DNS-rebinding pages.

**Recommended boundary.** Even with the built-in network check, the address should not be reachable from the
internet at all:
- Do not forward a port to Printport.
- If a reverse proxy publishes it under a public DNS name, add an IP allowlist (LAN and Tailscale only) at the
  proxy, keep TLS, and add rate limiting or CrowdSec if you have them.
- Use Tailscale, or another VPN, for access away from home.

**Optional administrator lock.** Create one administrator with `printport-admin create-admin <name>` (optionally
with TOTP in local mode). From then on, these operations ask for that administrator's password, and code if set
up, and stay unlocked for 15 minutes in that browser:
- API tokens;
- AI provider credentials and ChatGPT sign-in;
- AI routing (billed APIs);
- the update channel;
- printer access codes.

Everything else stays open. Without an administrator, those operations are open to the allowed networks too.

## Sign-in with Authentik

To use Authentik instead of local accounts:

1. Put Printport behind your Traefik/Authentik forward-auth.
2. Set the following:

```
PRINTPORT_AUTH=authentik
PRINTPORT_AUTHENTIK_OUTPOST_URL=https://auth.example.com/outpost.goauthentik.io/auth/traefik
PRINTPORT_ADMIN_GROUP=authentik Admins
```

Printport verifies the session cookie against the outpost on every request and requires
the administrator group. Identity headers sent by the browser are never trusted.
Machine-to-machine clients use scoped API tokens; do not bypass Authentik for them.

## External PostgreSQL

1. Remove `db` from `COMPOSE_PROFILES`.
2. Set `PRINTPORT_DB_HOST`, `_PORT`, `_NAME` and `_USER`.
3. Put the password in `secrets/db_password`, or point `PRINTPORT_DATABASE_URL_FILE` at a
   mounted file.

The user needs to own its database, because schema migrations create tables.

## Health endpoints

- `GET /healthz` is liveness. It does not depend on the database.
- `GET /readyz` is readiness: the database is reachable and migrated. It returns 503
  otherwise. Used by the image `HEALTHCHECK`.

Both are unauthenticated and reveal only status and version.

## Configuration reference

See `env.example`. Every variable is `PRINTPORT_*`; secrets are only ever read from `*_FILE`
paths.
