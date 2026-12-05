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
  - Browser regression harness (a DOM test runner in CI) and tests for the browser fixes made in 0.9.0-beta.1 that
    have none yet: a late light answer for another printer, switching from A to B and staying on A, and switching A→B→A before
    an answer for the first A arrives (`app.js`); the
    add-spool wizard (swatch edits, a product change and spool-only edits clear or keep a chosen product as intended,
    an identification result is bound to the link and photos it was sent for, a code image decoded for an earlier
    scan is dropped); printer detection answers dropped after the address changes (`printers.js`);
    a profile proposal dropped after leaving the page (`profilebuilder.js`); export errors shown in the dialog
    (`profileexport.js`); the printer link cleared when the model changes, `aria-checked` validation radios, a
    file-read error shown, a newer archive preview kept open, an archive import completed after its preview (today
    only a source check guards it), and a filament preset imported from the Machine tab with no profile selected
    opening on the Filament tab (`profiles.js`); late loader failures for another spool, and a late specification
    save that updates its own spool and never the one shown since, including a return to that spool before it
    finishes (`spooldetail.js`); an error answer for the provider list and the reconnect action after a password
    change (`settings-ai.js`); one two-factor enrolment at a time (`auth.js`). The order of product answers in
    `spooldetail.js` already has a Node regression test. Until the harness exists, the archive import, the
    spool-detail save and the custom printer-name cases are checked by hand in a real browser during the clean-room
    acceptance of each candidate, with the evidence kept with the release record.
  - A concurrency test that adds an extra field while a settings write runs (today the test holds the shared lock
    directly; both writers take it, and one Printport process per database is the supported deployment).
  - Concurrent HTTP PATCH tests of one filament on PostgreSQL (today the test drives two concurrent updates through
    the update function on SQLite; PostgreSQL takes the row lock `SELECT … FOR UPDATE` in the same code path).
  - Spool edits are serialised per spool inside one Printport process; several processes against one database are not
    a supported deployment, and a cross-process lock would be needed before they are.
  - Printer links are deliberately permissive: a profile keeps its linked printer unless both the printer and the
    profile name a model Printport recognises and the two differ. A linked profile relabelled with an unrecognised or
    custom model (for example a Voron, or `Ender-3 V3`, which Printport does not know yet) keeps the linked printer's
    machine context; the person can unlink it.
  - Browser state races: AI Import history and photo bench (six-photo limit across concurrent selections, results
    after Back).
  - Interface details: keep zero values from labels, re-enable an Ask AI proposal after an edit, list slots by
    occupancy in “Loaded in printer”, keep custom anchors with their own bundled image, show bundled-photo credits
    beside the Live printer photo.
  - Server polish: SemVer build metadata in the update feed and serialized feed refreshes; Anthropic 503 cooldown;
    comparison runs excluded from fallback statistics; identification links checked over the full time window;
    sign-in helper socket timeouts; barcode lookup without a manufacturer; relative data-sheet links; camera URL
    check when a printer's address changes.
  - The `filament_lab` development prototype (not shipped in the image): its label format.

Accepted for 0.9.0-beta.1 by the project owner (2026-12-05), subject to manual acceptance testing: the browser
automation deferral above, the permissive printer links, and per-spool serialisation within one Printport process.
Chamber-light switching is the only enabled printer-control capability in this beta. It is off for every printer
until an administrator turns it on for that printer, and a switch addresses only the selected printer.

Not planned: printer control beyond the chamber light, firmware or printer settings changes.
