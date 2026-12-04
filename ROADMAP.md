# Roadmap

Printport is in beta (0.9). Planned, in rough order:

- **1.0:** stable database schema and upgrade path; Stable release channel; an upgrade test from every 0.9 beta.
- **Printers:** physical validation of the Bambu Lab, PrusaLink and Klipper MMU adapters (currently fixture-tested);
  Bambu Lab certificate pinning (trust on first use) instead of unverified LAN TLS.
- **Hardware pictures:** more bundled photos with redistributable licences (manufacturer permission requests are
  pending); community contributions under the rules in `services/printport/static/hardware/SOURCES.md`.
- **Bundled database image:** decide between the official PostgreSQL image (shipped) and a derived image with a
  rebuilt `gosu` (Debian, drop-in) or an ICU-initialised Alpine variant (new installations); measurements and
  trade-offs in `docs/VULNERABILITIES.md`.
- **Cryptographic agility and post-quantum readiness** (assessment: `docs/SECURITY-CRYPTO.md`). Printport is not
  post-quantum secure as a whole today: only outbound TLS key exchange is hybrid post-quantum.
  - keep hybrid post-quantum TLS key exchange (X25519MLKEM768, already used for outbound connections) with a CI
    check on the bundled OpenSSL; reverse-proxy guidance for inbound HTTPS;
  - versioned credential envelope (`pp2`, AES-256-GCM with key identifiers and row binding) read support first,
    then writes; existing credentials and AI authorizations keep working without signing in again;
  - keyring with administrator-initiated rotation and re-encryption (`printport-admin keys`), included in backups;
  - a machine-readable cryptographic bill of materials (CycloneDX CBOM) published with each release;
  - post-quantum release signatures (ML-DSA) once the signing ecosystem supports them.
- **Sign-in helper:** code-signed Windows and macOS builds of the ChatGPT sign-in helper.
- **Labels:** more label printers and templates.
- **Audit in the same transaction:** administrative audit entries for product, image and research changes are
  written to the application store after the change commits; a record that cannot be written is logged in full and
  the saved change is still acknowledged. Moving them into the inventory transaction would make the audit and the
  change atomic, including on retries.
- **Inventory authority for Printport-only records:** inventory writes (usage, research values) check the inventory
  authority in their own transaction. Printport-only records (profiles, product specifications) are still gated on the
  mode chosen at startup; check the current mode there too, so a running instance stops all writes after a move to
  shadow or retirement.
- **Review follow-ups for 0.9.x** (from the initial import review; none affects authentication, credentials or stored
  data, because the server checks every write with expected values, versions and idempotency keys):
  - Browser state races: stale results in the add-spool wizard (manual search, code-image decoding, identification
    controls), AI Import history and photo bench (six-photo limit across concurrent selections, results after Back),
    and the enrollment form's double submit.
  - Interface details: keep zero values from labels, re-enable an Ask AI proposal after an edit, list slots by
    occupancy in “Loaded in printer”, keep custom anchors with their own bundled image, show bundled-photo credits
    beside the Live printer photo.
  - Server polish: SemVer build metadata in the update feed and serialized feed refreshes; Anthropic 503 cooldown;
    comparison runs excluded from fallback statistics; identification links checked over the full time window;
    sign-in helper socket timeouts; barcode lookup without a manufacturer; relative data-sheet links; camera URL
    check when a printer's address changes; a total deadline for relay probes.
  - The `filament_lab` development prototype (not shipped in the image): input validation and its label format.

Not planned: printer control beyond the chamber light, firmware or printer settings changes.
