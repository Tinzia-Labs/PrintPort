# Continue with ChatGPT

Printport can use your ChatGPT plan (Plus or Pro) for photo identification. This
uses OpenAI's Sign in with ChatGPT for self-hosted apps, under **Printport's own** app
registration and installation ID. It never uses the Codex client or Codex credentials, and
never reads browser cookies.

## Your plan is yours alone

OpenAI's [Sign in with ChatGPT Terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) (section 3.1)
do not allow one person's plan to serve another person's requests. Printport therefore keeps **application access**
and **AI provider authorization** separate.

| | Application access | Your ChatGPT plan |
|---|---|---|
| Who decides | `PRINTPORT_AUTH` (`local`, `authentik` or `none`) | You, when you connect it |
| No-login mode | Printport opens without signing in on the approved networks | Used only after you **sign in as yourself** (Settings → AI providers, or when Printport asks) |
| Local accounts | Every request is from the signed-in account | Used only for requests from the account that connected it |
| Authentik | Every request carries the Authentik user | Used only for requests from that Authentik user |

**How it is enforced**
- Each connection records who authorized it: the local account's permanent id (or the Authentik subject).
  It also records a fingerprint of that account's current password.
- A token is handed out in one place only, and only for a request from that same person, at the time of the request.
  Session renewal (refresh) happens only there, inside that person's request. Nothing renews or uses a plan in
  the background.
- **Routing and fallback:** for anyone else, the plan is skipped like an unavailable provider, and the request goes
  to the next provider they may use. Separately billed APIs are still used as a fallback only when an administrator
  authorized that. Choosing the plan explicitly is refused. A refusal never pauses the provider for its owner.
- **Cache:** results produced on your plan are reused only for you. Results from shared providers (a local Ollama
  server, a billed API key) are reused by everyone, as before.
- **Not able to use your plan:** other accounts, visitors in no-login mode who have not signed in as you, API
  tokens, scripts and background tasks.
- **Password resets:** if someone else resets your Printport password (in Settings or with `printport-admin`), the
  connection stops working until you connect it again. Changing your own password keeps it working.
- **Others' view:** other people see that the plan is yours ("owner's ChatGPT plan"), but not your ChatGPT account
  e-mail. Connections made by older versions have no recorded owner. They are not used until their owner connects
  them again.

**Personal sign-in (no-login mode).** "Sign in as yourself" asks for your Printport account's password, and the
two-factor code if you set one up. It lasts up to 12 hours in that browser and grants no administration: changing
credentials, tokens or AI billing still needs the administrator unlock. Everything else in Printport stays open
without signing in.

## Privacy notice and consent

Before you connect, Printport shows this notice, and you confirm it:

- Your plan is used only for your own requests in Printport, while you are signed in as yourself.
- Printport sends what you choose to analyse to OpenAI, only when you ask. This can be photos (with their metadata
  removed first), product names, product pages you supply, or slicer settings. Nothing is sent in the background.
- The sign-in tokens are encrypted on your Printport server with the installation's key. They never appear in the
  browser, logs, exports or support data. OpenAI's own terms and privacy policy apply to what is sent.
- Printport stores the ChatGPT account e-mail and subject to show you what is connected. It keeps the proposals the
  model returns, for your review. It also keeps a request history for usage statistics: time, task, provider,
  model, duration, token counts, OpenAI's request id and any error. Prompts and images are not in the history.
- Usage counts toward your plan's limits. After connecting, Printport shows "You're using your ChatGPT plan" with a
  **Manage usage** link (chatgpt.com/settings/usage).

## Revoking access

- **Disconnect** in Settings → AI providers revokes the refresh token at OpenAI and deletes the stored tokens. Any
  administrator can disconnect a plan, but only its owner can connect or reconnect it.
- Deleting the provider does the same.
- You can also remove Printport under **ChatGPT Settings → Apps** at any time. Printport then asks you to connect
  again the next time you use the plan.

## Why there is no device code
- Device sign-in, like `codex login --device-auth`, would suit a remote Docker app best. It is not available to third-party clients.
- OpenAI's discovery document (`auth.openai.com/.well-known/openid-configuration`) lists only the `authorization_code` and `refresh_token` grants, and has no `device_authorization_endpoint`.
- The device-code endpoint used by Codex (`/api/accounts/deviceauth/usercode`) answers `invalid_client` ("This app is unavailable") for Printport's own registration, both `dynamic_agent_client` and issued `oaiapp_` clients. Checked 2026-12-02.
- Printport checks discovery again each time sign-in options are shown (`chatgpt_auth.methods()`). If OpenAI adds a device grant, it can be offered without changing the inference provider.

## How sign-in works
1. In Settings → AI providers, the person whose plan it is clicks **Continue with ChatGPT**, after reading and
   confirming the notice above. In no-login mode they sign in as themselves first.
2. **Printport's server** creates the PKCE verifier, `state` and `nonce`, keeps them in memory for 15 minutes, and opens OpenAI's authorize page.
   - The `state` also carries Printport's public address.
3. You approve access. OpenAI only allows a loopback return address, so it sends the browser to `http://127.0.0.1:1457/auth/callback`. Port 1457 is used because Codex uses 1455.
4. The browser gets back to Printport in one of two ways:
   - **With the Printport Sign-in app:** the browser returns to Printport automatically. The app sends it to `https://<printport>/#/settings/ai/chatgpt-return?…`.
     - The callback parameters travel in the URL **fragment**, which is never sent to a server or proxy.
     - The first time, the app asks once whether to trust that Printport address.
   - **Without it** (phones, or no download): the tab shows "can't be reached". You copy that address and paste it into the dialog.
5. Printport's page removes the result from the address bar and history, then posts it to Printport.
   - The server checks `state` (single use), the issued `oaiapp_` client and the ID token: OpenAI signature, audience, issuer and **nonce**.
   - It then exchanges the code with the verifier it holds.
   - **Tokens never leave the server.** The authorization code alone is useless without the verifier.
6. Tokens are stored encrypted (Fernet) and are never returned to the browser, logs, audit entries or diagnostics.
   - Printport refreshes them before expiry; refreshes are serialized and the refresh token rotates.
   - **Disconnect** revokes the sign-in at OpenAI.

## The Printport Sign-in app
- **What it is:** about 3 MB, written in Go and built into the image. Downloads come from Settings and require a signed-in session.

| Platform | File |
|---|---|
| Windows 10/11 | `Printport-Signin-Windows.exe` |
| macOS, Apple silicon | `Printport-Signin-macOS-AppleSilicon.zip` (contains *Printport Sign-in.app*) |
| macOS, Intel | `Printport-Signin-macOS-Intel.zip` (contains *Printport Sign-in.app*) |
| Linux x86-64 | `Printport-Signin-Linux-amd64.tar.gz` |
| Linux ARM64 | `Printport-Signin-Linux-arm64.tar.gz` |

- **What it does:** listens on `127.0.0.1:1457` only and makes no network requests. It holds no secrets, has no settings and stores no tokens.
  - It remembers which Printport addresses you trusted, in the user config folder (`Printport/signin-trusted.json`).
  - It closes 3 s after forwarding a sign-in, or after 15 idle minutes.
- **What it refuses:**
  - Addresses that aren't https, except http on loopback or private addresses.
  - Addresses with a path, query, fragment or user info.
- **Source and build:** `tools/signin-app/` (tests: `go test`); built by the `signin` stage in the `Dockerfile` (`build.sh`).

**Not yet code-signed:** the binaries are unsigned.
- **Windows:** SmartScreen asks once (*More info → Run anyway*).
- **macOS:** Gatekeeper blocks the first launch (*System Settings → Privacy & Security → Open Anyway*).
- **The fix:** an Authenticode certificate and an Apple Developer ID with notarization. Both are planned for a later release.
- **Until then:** pasting the address needs no download at all.

## Advanced fallback: credential file
- **What it is:** the Python helper (`helpers/printport-chatgpt-signin.py`) still works for unusual setups. It runs the PKCE flow on your computer and writes a 0600 credential file, which you upload in the dialog.
- **After the upload:** Printport immediately renews the sign-in, which rotates the refresh token, so the file stops working. The helper then offers to overwrite and delete it.
- **If renewal fails:** nothing is stored.

## Billing
| Provider type | Who pays |
|---|---|
| ChatGPT plan | Included usage of your Plus or Pro plan; no API bill. Heavy use can hit the plan's limits until they reset. |
| OpenAI API | Billed per request to your OpenAI Platform account, separately from any ChatGPT subscription |
| Ollama | Free, on your own hardware |
| OpenAI-compatible | Whatever that endpoint charges |

Settings shows this as a pill on each provider and as a note in the provider form and the sign-in dialog.

## Where the code lives
- **The sign-in, token handling, model discovery and error mapping** are the reusable package `services/printport_chatgpt/` (see its README), so other applications can use the same official flow with their own registration.
- **Printport's identity** is set in `services/printport/chatgpt_auth.py`.
- **Storage is unchanged:** secret names, setting keys and the credential format are the same, so existing sign-ins carry over.
- **Routing, fallbacks and usage-limit pauses** for all providers are described in `AI-PROVIDERS.md`.
