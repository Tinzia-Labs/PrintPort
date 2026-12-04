# Cryptography in Printport: inventory, agility and post-quantum readiness

Status: **architecture assessment** (0.9.0-beta.1). Nothing in this document changes keys, stored data or existing
authorizations. Changes it proposes are scheduled in `ROADMAP.md` ("Cryptographic agility") and will ship as
reviewed, backwards-compatible releases with their own upgrade notes.

## 1. Threat model in one paragraph

Printport is self-hosted on a home or small-office network. Its secrets are AI provider credentials (API keys,
ChatGPT OAuth tokens), integration secrets, TOTP secrets and session/API tokens. The relevant quantum risks are:
(a) **harvest now, decrypt later**: someone records TLS traffic today and decrypts it once a large quantum
computer exists, so key exchange must become post-quantum first; (b) **Grover's algorithm** roughly halves the
security of symmetric keys, so 128-bit keys become marginal for long-lived data while 256-bit keys stay strong;
(c) **forged signatures** (RSA/ECDSA) once Shor's algorithm is practical, which matters for signatures verified in
the future (releases, tokens), not for those already checked. Hashes (SHA-256) and password hashing (scrypt) are
affected only mildly.

## 2. Inventory (cryptographic bill of materials)

| # | Mechanism | Where | Algorithm today | Quantum exposure | Agility today |
|---|-----------|-------|-----------------|------------------|---------------|
| 1 | Stored credentials: AI API keys, ChatGPT tokens, integration secrets, TOTP secrets | `store.py`, `pgstore.py`, `schema.py` (`pp_secret`, `pp_user_mfa.secret`) | **Fernet** (AES-128-CBC + HMAC-SHA256), one key file `secrets/secret.key` (0600, generated on first start) | AES-128 → ~64-bit against Grover: adequate today, below the 256-bit target for long-lived secrets | Fernet tokens carry a version byte but **no key identifier**; a single key, no rotation tooling |
| 2 | Password hashing | `auth.py` | scrypt N=2^15, r=8, p=1, 32-byte output, 16-byte salt; format `scrypt$N$r$p$salt$hash` | minimal (Grover on preimages is impractical for memory-hard KDFs) | **versioned format**: parameters are stored per hash, so they can be raised with rehash-on-login |
| 3 | Session and API tokens | `auth.py`, `native.py` | 256-bit random (`secrets.token_urlsafe(32)`), stored as SHA-256 | none relevant | n/a (random bearer tokens; hashing can change with a prefix) |
| 4 | TOTP (MFA) | `mfa.py` | RFC 6238, HMAC-SHA1, 160-bit secret, 30 s; recovery codes HMAC-SHA256 | negligible (HMAC) | SHA1 is what authenticator apps support; the `otpauth` URI carries the algorithm |
| 5 | ChatGPT sign-in | `printport_chatgpt/auth.py`, sign-in helper | OAuth 2.0 + PKCE S256, `state`/`nonce` 192-bit, ID token **RS256** verified against OpenAI's JWKS | RS256 forgeable by a future quantum attacker (OpenAI's choice); tokens are short-lived and checked at sign-in | algorithm list is explicit in code; follows the provider's JWKS/discovery |
| 6 | Outbound TLS (AI providers, catalogs, update feed, Spoolman, Moonraker over HTTPS) | Python `ssl` via httpx | OpenSSL 3.5 defaults: TLS 1.3 with **X25519MLKEM768 hybrid key exchange** when the server supports it (verified from the 0.9.0-beta.1 image: `kex=X25519MLKEM768`), certificate verification on | key exchange already **post-quantum hybrid**; certificates are still RSA/ECDSA (web PKI) | follows the image's OpenSSL; no code pins groups or ciphers |
| 7 | Inbound TLS to the web app | the user's reverse proxy | Printport serves plain HTTP inside the Compose network; TLS terminates at the proxy | depends on the proxy | documentation (see 4.1) |
| 8 | Bambu Lab printers (MQTT over TLS, LAN) | `printport_printers/bambu.py` | TLS with **certificate verification disabled** (printers present a self-signed certificate) | classical LAN man-in-the-middle risk today; independent of quantum | to fix: pin the printer certificate on first use (roadmap) |
| 9 | Release integrity | GitHub Actions `release.yml` | image digests (SHA-256), SBOM and SLSA provenance attestations signed through Sigstore (ECDSA P-256) | signatures classical; digests fine | follows Sigstore/GitHub; digests are the primary pin |
| 10 | Content addressing | uploads, image cache keys, AI cache keys, idempotency keys | SHA-256 | negligible | n/a |
| 11 | Sign-in helper (Go) | `tools/signin-app` | Go 1.26 `crypto/tls` defaults for its HTTPS calls (X25519MLKEM768 preferred by default since Go 1.24); local callback on `127.0.0.1` only | key exchange post-quantum hybrid | follows the Go toolchain |

No custom cryptography is implemented anywhere: primitives come from OpenSSL (via Python `ssl`), `cryptography`
(Fernet), `hashlib`/`hmac` and PyJWT.

## 3. Findings

1. **Credential encryption is the main gap** (row 1): 128-bit AES, one key, no key identifier, no rotation. Every
   stored credential depends on one file. Compromise of the backup that contains both the database and the key
   file exposes all secrets (this is documented in `BACKUP.md`).
2. **Transport is in good shape**: outbound TLS already uses hybrid post-quantum key exchange; nothing to change in
   code, only keep OpenSSL/Go current (the Alpine base and Dependabot do this).
3. **Bambu TLS without verification** (row 8) is a present-day issue, unrelated to quantum, and is scheduled first.
4. Password hashing, tokens, TOTP and hashes need no change for quantum readiness.
5. Signatures (rows 5, 9) are controlled by OpenAI and Sigstore; Printport must only avoid hard-coding algorithms.

## 4. Proposed architecture

### 4.1 Hybrid TLS 1.3 (no code change)
- Document proxy settings that enable `X25519MLKEM768` for inbound HTTPS: Caddy 2.10+ and Traefik built with Go 1.24+
  do so by default; nginx and HAProxy when linked against OpenSSL 3.5+ (`ssl_ecdh_curve X25519MLKEM768:X25519`).
- CI check (roadmap): a test asserting the image's OpenSSL is ≥ 3.5 so a base-image change cannot silently drop
  hybrid key exchange.

### 4.2 Versioned credential envelope with AES-256-GCM
New stored values use a self-describing envelope; existing Fernet values stay readable forever:

```
pp2.<key-id>.<base64url(nonce 12 B)>.<base64url(ciphertext ‖ tag)>
  algorithm: AES-256-GCM; associated data: "printport:v2:" + table + ":" + record id + ":" + key-id
```

- `key-id`: first 8 hex characters of SHA-256 over the key, so the right key is found without trial decryption.
- Associated data binds a ciphertext to its row: a value copied to another record fails to decrypt.
- Reading: `pp2.` → keyring lookup; anything else → the legacy Fernet key (unchanged behaviour).
- Writing: always `pp2` with the active key, once the release that introduces it has been installed.
- Libraries: `cryptography`'s `AESGCM` (OpenSSL), already in the image; no new dependency.

### 4.3 Keyring and rotation
- `secrets/keyring/` holds one 32-byte key file per key-id plus `active` (the id used for new writes). The existing
  `secret.key` (Fernet) is imported read-only as the legacy key; it is never deleted automatically.
- `printport-admin keys status | add | activate <id> | rewrap [--dry-run] | retire <id>`:
  `rewrap` re-encrypts values in batches, inside transactions, verifying each by decrypting after writing; `retire`
  refuses while any value still uses that key.
- Rotation is always an explicit administrator action. Upgrading never rotates keys and never re-encrypts on its
  own, so **existing AI authorizations (ChatGPT tokens, API keys) keep working unchanged**.
- Backups: `BACKUP.md` gains the keyring directory; restore checks that every key-id in the data is present.

### 4.4 Cryptographic bill of materials (CBOM)
- Keep the table in section 2 as the human-readable CBOM, reviewed in every pull request that touches
  cryptography (CodeRabbit path instruction and `CONTRIBUTING.md`).
- Machine-readable: publish a CycloneDX 1.6 CBOM (`cryptographic-asset` components for rows 1–11) as a release
  asset next to the SBOMs.

### 4.5 Later, when standards and ecosystems are ready
- Signed release metadata with ML-DSA (FIPS 204) once Sigstore or GitHub attestations offer it; until then images
  are pinned by digest.
- Post-quantum certificates on the web PKI are out of Printport's control; nothing to do in the application.
- Bambu printers: pin the certificate presented on first connection (trust on first use, shown in the UI with a
  "certificate changed" warning), as soon as the change can be tested on real printers.

## 5. Migration plan (no production keys rotated, no authorization invalidated)

| Step | Release | What changes | Compatibility |
|------|---------|--------------|---------------|
| 1 | 0.9.x | This assessment; CBOM table; OpenSSL ≥ 3.5 check in CI | none |
| 2 | 0.10 | Read support for `pp2` envelopes and the keyring, behind no flag; still **writes Fernet** | a downgrade to 0.9 keeps working |
| 3 | 0.11 | Writes `pp2` with a keyring key created at upgrade; legacy Fernet values stay as they are | downgrade to 0.10 still reads everything |
| 4 | 0.11+ | `printport-admin keys rewrap` available; administrators decide if and when to run it | reversible by restoring the backup |
| 5 | later | Bambu certificate pinning; ML-DSA release signatures when available | opt-in, documented |

Each step ships with tests: legacy Fernet values decrypt after the upgrade; tampered, truncated or row-swapped
`pp2` values fail closed; rewrap is idempotent and resumable; a ChatGPT connection made before the upgrade still
works after it without signing in again.

## 6. Static analysis findings reviewed (CodeQL, 0.9.0-beta.1)

Every CodeQL alert on the release branch was investigated. Nine were real and are fixed in code: log injection in
three log lines, two error answers now built from explicit messages, a test socket bound to every interface, a
world-readable test fixture directory (the relay test now runs as the caller with a private directory), and a
polynomial-time regular expression in the redaction of fallback audit log lines (now a linear per-word scan, with a
timing test). The three below were checked against the code and are false positives; each is dismissed in
code scanning with this reasoning, not suppressed in the source.

| Alert | Location | Why it is not a vulnerability |
|---|---|---|
| `py/clear-text-logging-sensitive-data` | `services/printport/store.py`, the `stats` command | The flagged value is `secrets_available`, a boolean that says whether the encryption key is configured. `stats()` prints the schema version, row counts of non-secret tables and the file size; it never reads the `secrets` table or any key material. The name contains "secret", which is what the rule matches. |
| `py/weak-sensitive-data-hashing` | `services/printport_inventory/core/tags/openprinttag.py`, `uuid5_bytes` | SHA-1 here is the hash that RFC 9562 (formerly RFC 4122) prescribes for name-based version 5 UUIDs, called with `usedforsecurity=False`. It derives a stable identifier from an NFC tag's serial number (which is printed in every tag read and is not secret), so that other OpenPrintTag readers compute the same UUID. A different hash would break that interoperability and add no protection. |
| `go/unvalidated-url-redirection` | `tools/signin-app/main.go`, `/auth/callback` | The redirect target is built by `returnURL()` from `originFromState()`, which keeps only scheme and host (no user info, path, query or fragment) and requires `https`, or `http` only for a loopback or private address. A redirect happens only to an origin the person already trusted on this computer, or after they confirm that exact origin on a page that names it, using a one-time nonce. The callback query is OpenAI's authorization answer for that sign-in. |
