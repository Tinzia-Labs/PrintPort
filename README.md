# Printport

Self-hosted filament inventory, printer monitoring, labels and filament profiles for 3D printing, with optional
AI-assisted product import.

> **Status: beta (0.9.0-beta.1).** The database schema and interfaces may still change before 1.0; every change
> comes with an automatic migration and upgrade notes. Back up before upgrading.

- **Inventory:** spools, filaments and vendors with weights, usage, locations and QR labels. Imports an existing
  Spoolman database and can answer Spoolman-style QR links and API calls.
- **Printers:** read-only monitoring for Klipper/Moonraker (including Creality K-series CFS, Happy Hare, AFC and
  ACE), Bambu Lab LAN mode and PrusaLink, with discovery on your network.
- **Profiles:** filament profiles and calibration records; preflight checks against your slicer's presets.
- **Labels:** printable spool labels with QR codes.
- **AI import (optional):** identify a spool from a photo of its label with a local Ollama model, the OpenAI or
  Anthropic APIs, any OpenAI-compatible endpoint, or your ChatGPT plan.
- **Live view:** your printer and filament units with live spool colours, remaining filament and the feeding slot,
  drawn as illustrations or on a photo of your own hardware (uploaded photos stay on your server, metadata
  removed).
- **Sign-in:** Printport accounts with optional TOTP two-factor, an external forward-auth provider, or no-login
  mode for trusted home networks. A connected ChatGPT plan is used only by the person who connected it.

## Install

```sh
mkdir printport && cd printport
# download compose.yaml, env.example, go2rtc.example.yaml and install.sh from deploy/
sh install.sh
docker compose up -d
```

Full instructions: [docs/INSTALL.md](docs/INSTALL.md). Upgrades: [docs/UPGRADE.md](docs/UPGRADE.md).
Backups: [docs/BACKUP.md](docs/BACKUP.md). AI providers: [docs/AI-PROVIDERS.md](docs/AI-PROVIDERS.md).

Images: `ghcr.io/tinzia-labs/printport:<version>` for linux/amd64 and linux/arm64, built on GitHub-hosted runners
with SBOMs and build-provenance attestations (`gh attestation verify oci://ghcr.io/tinzia-labs/printport@<digest>
--repo Tinzia-Labs/PrintPort`). Channels: `beta` (pre-releases) and `stable`; always pin an explicit version,
ideally with its digest.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -r services/printport/requirements.txt -r .github/requirements-ci.txt
.venv/bin/python -m unittest discover -s tests -t .
docker build -t printport:dev .
```

Tests use synthetic fixtures only. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

Please report vulnerabilities privately: see [SECURITY.md](SECURITY.md). Cryptography and post-quantum readiness:
[docs/SECURITY-CRYPTO.md](docs/SECURITY-CRYPTO.md). Known vulnerabilities and their applicability: [docs/VULNERABILITIES.md](docs/VULNERABILITIES.md).

## License

Printport is licensed under the GNU Affero General Public License v3.0 or later ([LICENSE](LICENSE)).
It includes third-party components under their own licenses: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Bundled hardware photos keep their own Creative Commons licences
([SOURCES.md](services/printport/static/hardware/SOURCES.md)).
