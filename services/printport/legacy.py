"""Compatibility listener on the old Spoolman address (host port 7912).

After cutover the standalone Spoolman is stopped. Labels printed by Spoolman encode
``<base_url>/spool/show/<id>`` (base_url https://spoolman.example.com/), and LAN tools
were configured with http://<host>:7912. This listener keeps both working without
weakening access:

* ``GET /spool/show/<id>`` (and other UI paths) redirect to Printport, where Authentik
  still protects the page. A redirect reveals nothing.
* ``/api/v1/...`` is served only to scoped Printport API tokens (Authorization:
  Bearer ppt_…); the main application enforces the token and its scopes. Anything
  else gets 401 with a pointer to the new address. There is no anonymous API access.
"""
from __future__ import annotations

import json
import os
import re

SHOW = re.compile(r'^/spool/show/(\d{1,9})/?$')


def build(main_app):
    from services.printport import config
    origin = config.public_origin()

    async def send_json(send, status, body, headers=()):
        await send({'type': 'http.response.start', 'status': status,
                    'headers': [(b'content-type', b'application/json'), *headers]})
        await send({'type': 'http.response.body', 'body': json.dumps(body).encode()})

    async def app(scope, receive, send):
        if scope['type'] == 'lifespan':
            while True:
                msg = await receive()
                if msg['type'] == 'lifespan.startup':
                    await send({'type': 'lifespan.startup.complete'})
                else:
                    await send({'type': 'lifespan.shutdown.complete'})
                    return
        if scope['type'] != 'http':
            return
        path = scope.get('path', '/')
        if path == '/api/v1' or path.startswith('/api/v1/'):
            auth = dict(scope.get('headers', [])).get(b'authorization', b'')
            if auth.startswith(b'Bearer ppt_'):
                return await main_app(scope, receive, send)
            return await send_json(send, 401, {'message': 'Spoolman has moved into Printport. Use '
                                                          f'{origin}/api/v1 or this address with a scoped Printport API token.'})
        if scope['method'] not in ('GET', 'HEAD'):
            return await send_json(send, 405, {'message': 'Not supported'})
        m = SHOW.match(path)
        target = f'{origin}/#/inventory/spool/{m.group(1)}' if m else f'{origin}/'
        await send({'type': 'http.response.start', 'status': 302,
                    'headers': [(b'location', target.encode()), (b'cache-control', b'no-store'),
                                (b'content-type', b'text/plain')]})
        await send({'type': 'http.response.body', 'body': b'Moved to Printport'})
    return app
