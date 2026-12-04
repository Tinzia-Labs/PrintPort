# Security policy

## Supported versions

Only the latest beta release receives fixes while Printport is in beta (0.9.x). After 1.0, the latest minor
release of the Stable channel is supported.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting for this repository
(**Security → Report a vulnerability**). Include the version (Settings → System → About), the deployment
type and steps to reproduce. We aim to acknowledge reports within 7 days.

## Scope notes

- **No-login mode** (`PRINTPORT_AUTH=none`) is designed for trusted networks only. An installation published to
  the internet in this mode is a configuration error, not a vulnerability. Bypasses of the built-in network,
  host or CSRF checks are in scope.
- The optional go2rtc camera relay must never be published directly; its API is unauthenticated.
- Printport never sends printer commands except the chamber light switch, if you enable it.
- Release images are scanned with Trivy in CI and at release; critical or high findings block a release unless a
  reviewed, time-limited exception is recorded in `.trivyignore.yaml` with its justification.
- Uploaded photos (labels, hardware) are re-encoded and stripped of metadata; parsing bugs in that path are in scope.

## Verifying a release

```sh
gh attestation verify oci://ghcr.io/tinzia-labs/printport@sha256:<digest> --repo Tinzia-Labs/PrintPort
```

Each GitHub release lists the image digest and attaches the SBOMs (SPDX, CycloneDX), the Trivy report and a
SHA-256 manifest of the source files.
