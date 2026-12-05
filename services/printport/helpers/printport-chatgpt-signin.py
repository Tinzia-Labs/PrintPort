#!/usr/bin/env python3
"""Printport: Continue with ChatGPT (workstation helper).

Run this once on the computer whose browser you use. It signs Printport in with your
ChatGPT account using OpenAI's documented flow for open-source, self-hosted tools:
Authorization Code with PKCE and a 127.0.0.1 callback. It then writes a credential
file (owner-only permissions) that you upload in Printport -> Settings -> AI Providers.

* Printport's own client registration and host identifier are used; this is not the
  Codex client and it reads no browser or Codex credentials.
* Only 127.0.0.1 is listened on, only until the callback arrives (10 minutes at most).
* Nothing is sent anywhere except to auth.openai.com. Delete the file after uploading.

Requires Python 3.9+ and nothing else.
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

HOST_ID = '__HOST_ID__'
CLIENT_ID = '__CLIENT_ID__'            # dynamic_agent_client on first sign-in, then Printport's issued oaiapp_ ID
PRINTPORT_URL = '__PRINTPORT_URL__'
ISSUER = 'https://auth.openai.com'
RESOURCE = 'https://api.openai.com/v1'
SCOPE = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'
PORTS = range(1455, 1465)
OUT = 'printport-chatgpt-credential.json'


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def claims(token):
    part = token.split('.')[1]
    return json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))


def main():
    with urllib.request.urlopen(ISSUER + '/.well-known/openid-configuration', timeout=15) as r:
        doc = json.load(r)
    if doc.get('issuer') != ISSUER:
        sys.exit('Unexpected OpenAI issuer; stopping.')
    verifier = b64url(secrets.token_bytes(48))
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state, nonce = b64url(secrets.token_bytes(24)), b64url(secrets.token_bytes(24))
    result = {}
    done = threading.Event()

    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):        # never print the code
            pass

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path != '/auth/callback':
                self.send_error(404)
                return
            q = dict(urllib.parse.parse_qsl(url.query))
            if q.get('state') != state:
                self.send_error(400, 'State mismatch')
                return
            result.update(q)
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            msg = 'Sign-in was cancelled.' if q.get('error') else 'Signed in. You can close this tab and return to the terminal.'
            self.wfile.write(f'<!doctype html><title>Printport</title><p style="font:16px sans-serif">{msg}</p>'.encode())
            done.set()

    server = None
    for port in PORTS:
        try:
            server = http.server.HTTPServer(('127.0.0.1', port), Callback)
            break
        except OSError:
            continue
    if server is None:
        sys.exit('Ports 1455-1464 on 127.0.0.1 are all busy; close another sign-in helper and retry.')
    redirect = f'http://127.0.0.1:{server.server_port}/auth/callback'
    params = {'client_id': CLIENT_ID, 'ext_agent_host_id': HOST_ID, 'response_type': 'code', 'redirect_uri': redirect,
              'scope': SCOPE, 'resource': RESOURCE, 'state': state, 'nonce': nonce, 'code_challenge': challenge,
              'code_challenge_method': 'S256'}
    if CLIENT_ID == 'dynamic_agent_client':
        params['agent_name_hint'] = 'Printport'
    url = doc['authorization_endpoint'] + '?' + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    threading.Thread(target=server.serve_forever, daemon=True).start()   # listener first, then the browser
    print('Opening your browser to sign in with ChatGPT. If it does not open, visit:\n\n  ' + url + '\n')
    webbrowser.open(url)
    if not done.wait(600):
        server.shutdown()
        sys.exit('Timed out after 10 minutes without a sign-in.')
    server.shutdown()
    if result.get('error'):
        sys.exit(f'Sign-in did not complete: {result["error"]}')
    issued = result.get('client_id') or (CLIENT_ID if CLIENT_ID != 'dynamic_agent_client' else None)
    if not issued or (CLIENT_ID != 'dynamic_agent_client' and issued != CLIENT_ID):
        sys.exit('OpenAI returned an unexpected client ID; stopping.')
    form = urllib.parse.urlencode({'grant_type': 'authorization_code', 'client_id': issued, 'code': result['code'],
                                   'code_verifier': verifier, 'redirect_uri': redirect, 'resource': RESOURCE}).encode()
    req = urllib.request.Request(doc['token_endpoint'], data=form, headers={'Content-Type': 'application/x-www-form-urlencoded'})
    saved = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.load(r)
    except urllib.error.HTTPError as exc:
        sys.exit(f'OpenAI refused the code exchange ({exc.code}).')
    idc = claims(tok['id_token'])
    if idc.get('nonce') != nonce or idc.get('iss') != ISSUER or issued not in ([idc['aud']] if isinstance(idc.get('aud'), str) else idc.get('aud', [])):
        sys.exit('The ID token did not match this sign-in (nonce, issuer or audience); stopping.')
    record = {'format': 'printport-chatgpt-credential', 'version': 1, 'email': idc.get('email'), 'issuer': ISSUER,
              'subject': idc.get('sub'), 'client_id': issued, 'ext_agent_host_id': HOST_ID, 'id_token': tok['id_token'],
              'access_token': tok['access_token'], 'refresh_token': tok.get('refresh_token'), 'token_type': tok.get('token_type', 'Bearer'),
              'expires_in': tok.get('expires_in'), 'scopes': sorted(set((tok.get('scope') or SCOPE).split())),
              'saved_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(saved)), 'saved_at_epoch': saved}
    if not record['refresh_token']:
        sys.exit('OpenAI did not grant offline access; Printport could not keep the sign-in. Nothing was saved.')
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix='.printport-chatgpt-', dir=os.path.dirname(os.path.abspath(OUT)))  # new, owner-only
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(record, f)
        os.replace(tmp, OUT)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print(f'Signed in as {record["email"] or record["subject"]}.\n\nNow upload {os.path.abspath(OUT)} in '
          f'{PRINTPORT_URL}/#/settings/ai (Continue with ChatGPT -> Advanced). Printport renews the sign-in at once, '
          f'so the file stops working after the upload.')
    if sys.stdin and sys.stdin.isatty():
        try:
            input('\nPress Enter after uploading to delete the file (Ctrl+C keeps it)... ')
        except (KeyboardInterrupt, EOFError):
            print('\nKept the file. Delete it yourself after uploading.')
            return
        wipe(OUT)
        print('Deleted the credential file.')


def wipe(path):
    """Overwrite, then remove. Best effort on SSDs and copy-on-write file systems."""
    try:
        size = os.path.getsize(path)
        with open(path, 'r+b') as f:
            f.write(b'\0' * size)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


if __name__ == '__main__':
    main()
