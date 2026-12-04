# Printport web application (`services/printport`)

The FastAPI application that serves the Printport web interface and API.

- `serve.py`: process entry point. `preview.py`: application, routing and security middleware.
- `static/`: the single-page interface (Live, Inventory, Add Spool, Labels, Profiles, Settings), served from a
  fixed allow-list.
- `auth.py` and `mfa.py`: sign-in modes (`none`, `local` accounts with optional TOTP, or an external
  forward-authentication provider such as Authentik).
- `ai*.py`: AI providers (Ollama, OpenAI, Anthropic, OpenAI-compatible endpoints, ChatGPT plan), with the
  provider address guard and encrypted credentials.
- `api_*.py`: REST endpoints. The OpenAPI document is served at `/api/docs`.

Security properties:
- The container runs as a non-root user with a read-only root filesystem.
- Changes made from the browser require a same-origin request header (CSRF protection).
- Secrets are encrypted at rest and never returned to the browser.
- The optional camera relay (go2rtc) is only reachable through Printport's authenticated stream endpoint.

Run it with Docker Compose: see `docs/INSTALL.md`.
