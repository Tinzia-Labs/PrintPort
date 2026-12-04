"""Container entry point: uvicorn with Printport's port, proxy and logging settings.

PRINTPORT_PORT                 listen port inside the container (default 8080)
PRINTPORT_TRUSTED_PROXIES      comma-separated proxy addresses whose X-Forwarded-For is
                               trusted (default: none; set to your reverse proxy's IP)
PRINTPORT_LOG_LEVEL            debug | info | warning | error (default info)
PRINTPORT_LOG_FORMAT           text | json (default text)
PRINTPORT_ACCESS_LOG           enabled | disabled (default disabled)
"""
from __future__ import annotations

import json
import logging
import sys
import time

import uvicorn

from services.printport import config


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(record.created)), 'level': record.levelname.lower(),
               'logger': record.name, 'message': record.getMessage()}
        if record.exc_info:
            out['exception'] = self.formatException(record.exc_info)
        return json.dumps(out)


class AccessLogFilter(logging.Filter):
    """Optional access log (PRINTPORT_ACCESS_LOG=enabled): method, path and status only. The client address and
    the query string (which can hold search text or a camera token) are never written."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            _client, method, path, version, status = args
            record.args = ('-', method, str(path).split('?', 1)[0][:300], version, status)
        return True


def log_config(level: str, fmt: str) -> dict:
    formatter = {'()': JsonFormatter} if fmt == 'json' else {'format': '%(asctime)s %(levelname)s %(name)s: %(message)s'}
    return {'version': 1, 'disable_existing_loggers': False,
            'formatters': {'default': formatter},
            'filters': {'access': {'()': AccessLogFilter}},
            'handlers': {'stdout': {'class': 'logging.StreamHandler', 'stream': 'ext://sys.stdout', 'formatter': 'default'},
                         'access': {'class': 'logging.StreamHandler', 'stream': 'ext://sys.stdout', 'formatter': 'default',
                                    'filters': ['access']}},
            'root': {'level': level.upper(), 'handlers': ['stdout']},
            'loggers': {'uvicorn': {'level': level.upper()},
                        'uvicorn.access': {'level': level.upper(), 'handlers': ['access'], 'propagate': False}}}


def main() -> int:
    level = (config.env('PRINTPORT_LOG_LEVEL', default='info') or 'info').lower()
    fmt = (config.env('PRINTPORT_LOG_FORMAT', default='text') or 'text').lower()
    if level not in ('debug', 'info', 'warning', 'error') or fmt not in ('text', 'json'):
        print('Invalid PRINTPORT_LOG_LEVEL or PRINTPORT_LOG_FORMAT', file=sys.stderr)
        return 2
    try:
        config.auth_mode()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not config.public_origin():
        print('PRINTPORT_PUBLIC_URL is not set (e.g. http://printport.local:8080); browser changes will be refused '
              'until it matches the address you open Printport with.', file=sys.stderr)
    proxies = config.env('PRINTPORT_TRUSTED_PROXIES', default='') or ''
    uvicorn.run('services.printport.app:app', host='0.0.0.0', port=int(config.env('PRINTPORT_PORT', default='8080')),
                proxy_headers=bool(proxies), forwarded_allow_ips=proxies or None, server_header=False,
                access_log=config.env('PRINTPORT_ACCESS_LOG', default='disabled') == 'enabled',
                log_config=log_config(level, fmt))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
