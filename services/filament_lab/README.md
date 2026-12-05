# Scan-first isolated prototype

Run `python3 -m services.filament_lab.server`, then open
`http://127.0.0.1:18765`. This binds only to loopback and uses a temporary
SQLite database with a synthetic product. It cannot access production Spoolman
or the printer, and its data disappears when stopped. HTTPS is required for
camera access on devices where loopback is not a secure context.

The prototype provides a responsive manual/scan form, native BarcodeDetector
camera scanning where browser formats are supported, keyboard-wedge scanners,
local barcode lookup, editable preview and quantity-based creation of distinct
spool IDs. It is a development slice, not the first usable release: durable fixture data,
Spoolman API integration, authentication, printer mocking and broader browser
and user testing remain outstanding.

The fixture dashboard includes light, dark and system theme preferences and
simulated unknown printer readings. SpoolmanDB name search is read-only,
bounded, cached for one hour, and requires explicit selection; it does not
claim that a search result matches a barcode. Camera support varies by browser; permission or device failures require manual entry or a hardware scanner. This remains a development prototype, not an authenticated service.

Barcode lookup checks the local association first. For an unrecognized numeric
GTIN, the published Open Filament Database SQLite snapshot is fetched over
HTTPS and cached in memory for one hour; all exact matches are shown for user
selection, including ambiguous codes. Downloads and decompression are bounded.
The MIT-licensed source is https://github.com/OpenFilamentCollective/open-filament-database;
its bulk data is at https://api.openfilamentdatabase.org/. No inferred barcode
matches are created. SpoolmanDB remains a separate name search. The local ZXing
bundle provides camera decoding across supported browsers and generates printable
QR labels containing distinct fixture spool IDs; camera permissions and secure
context requirements still apply. Barcode scanner and printed-label behavior
must be validated on actual mobile devices before release.
