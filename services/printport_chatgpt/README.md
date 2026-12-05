# printport_chatgpt: Sign in with ChatGPT for self-hosted apps

This package lets a self-hosted application use its owner's ChatGPT plan through OpenAI's official **Sign in with ChatGPT** flow for open-source and self-hosted tools. It never uses the Codex client, Codex credentials or browser cookies.

| Module | What it does |
|---|---|
| `auth.py` | Authorization Code + PKCE held by the server (`start_sign_in` / `complete_sign_in`); credential-file transfer (`import_credential`); encrypted storage through the host's `CredentialStore`; serialized refresh with token rotation (`TokenManager`); revocation (`revoke`) |
| `models.py` | `parse_models`: `GET /v1/models` answers `{"models": [...]}`. Keeps `visibility == "list"` in server order and reads `slug`, `display_name` and `input_modalities` (vision). `default_models` picks the first general model for text and the first image-capable one for photos |
| `errors.py` | The documented plan-usage error codes, and `{"detail": …}` admission errors, mapped to a status, a message and an action (`limit`, `retry`, `sign_in`, `capability`, `blocked`) |

## Using it in an application
```python
from services.printport_chatgpt import auth
auth.configure(auth.AppIdentity(name='Thingport', file_format='thingport-chatgpt-credential',
                                public_url_setting='THINGPORT_PUBLIC_URL', helper_template=None))
# person: the signed-in person making this request, from the host's own authentication: a plan serves only
# the person who connected it, so a request without that person (or by anyone else) is refused
token = await auth.TokenManager(store).access_token(provider_id, person=person)   # store implements auth.CredentialStore
```
Then call `POST https://api.openai.com/v1/responses` with `store: false` and `stream: true`. Count only `response.completed` as success, and map failures with `errors.describe`.

Printport's wiring is `services/printport/chatgpt_auth.py`. It sets the identity, then aliases the module, so existing imports share one state.

## Rules each application keeps
- **Its own registration:** a `dynamic_agent_client` first registration with its own `agent_name_hint`, then its own issued `oaiapp_…` client and its own `ext_agent_host_id`.
  - Never copy another application's credential or host ID.
- **Tokens stay on the server:** they are encrypted at rest and never sent to the browser, logs or diagnostics.
- **Storage stays stable:** secret names (`ai.<provider>.chatgpt`) and setting keys (`chatgpt_host_id`, `chatgpt_client_<provider>`) must not change. Changing them would orphan existing sign-ins.
