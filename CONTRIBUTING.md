# Contributing

Thank you for helping. This repository is the source of record for Printport: from 0.9.0-beta.2 changes are made
here and nowhere else, and no code is copied in from another repository. Earlier development happened in a private
repository, whose history is kept there and is not published. See [docs/REPOSITORY-TRANSITION.md](docs/REPOSITORY-TRANSITION.md).

Before you open a pull request:

1. Open an issue first for larger changes, so we can agree on the approach.
2. Keep pull requests focused, with tests. Run `python -m unittest discover -s tests -t .`
3. Use **synthetic data only** in tests, fixtures, screenshots and examples:
   - addresses from `192.0.2.0/24`, `198.51.100.0/24` or generic private examples such as `192.168.10.x`;
   - host names under `example.com` / `example.test`;
   - no real printer serials, RFID tag payloads, photos with metadata, API keys, tokens or AI responses
     recorded from a real account.
4. Never weaken the security defaults: the CSRF/origin checks, the AI provider address guard, encrypted
   credentials, the read-only/non-root container, or the printer command restrictions.
5. Changes to cryptography (stored secrets, tokens, TLS, hashing, signatures) update the inventory in
   `docs/SECURITY-CRYPTO.md`. Database migrations must upgrade existing SQLite and PostgreSQL data without loss.
6. Hardware photos: only with a licence from the allow-list and an entry in
   `services/printport/static/hardware/SOURCES.md`; never photos of people or of devices showing serial numbers.
   See [docs/HARDWARE-IMAGE-CONTRIBUTION.md](docs/HARDWARE-IMAGE-CONTRIBUTION.md).
7. Pull requests are reviewed by the maintainers and by CodeRabbit; CI (tests on amd64 and arm64, CodeQL,
   Gitleaks, Trivy) must pass. Automated review supports but never replaces maintainer review.
8. By contributing you agree that your contribution is licensed under the AGPL-3.0-or-later.

Upstream code (for example the Spoolman-derived inventory engine in `services/printport_inventory`) keeps its
original license notices; see `UPSTREAM.md` there before changing it.
