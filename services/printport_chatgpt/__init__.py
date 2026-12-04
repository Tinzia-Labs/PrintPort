"""Reusable Sign in with ChatGPT support for self-hosted applications.

* ``auth``    sign-in (Authorization Code + PKCE held by the server), encrypted token
              storage through the host's :class:`auth.CredentialStore`, serialized refresh
              with rotation, revocation.
* ``models``  account-specific model discovery (``GET /v1/models`` → ``models[]``).
* ``errors``  the documented plan-usage error codes, mapped to messages and actions.

Nothing here imports a host application. See README.md.
"""
