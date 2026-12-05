"""Printport runtime configuration (environment only; nothing infrastructure-specific).

Every setting has a ``PRINTPORT_*`` name. The older ``PRINT_*`` names used by
early versions are still accepted as aliases so existing overlays keep working.

Secrets are never passed as plain variables: use the ``*_FILE`` variants (Docker/Compose
secrets or a 0400 bind mount).
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

AUTH_MODES = ('none', 'local', 'authentik')


def env(name: str, *aliases: str, default: str | None = None) -> str | None:
    for key in (name, *aliases):
        value = os.environ.get(key)
        if value not in (None, ''):
            return value
    return default


def read_secret(name: str, *aliases: str) -> str | None:
    """Value of ``NAME_FILE`` (preferred) or ``NAME``; surrounding whitespace removed."""
    path = env(name + '_FILE', *(a + '_FILE' for a in aliases))
    if path:
        return Path(path).read_text(encoding='utf8').strip()
    return env(name, *aliases)


def public_origin() -> str:
    """Scheme://host[:port] the browser uses. Exact match is required on every mutation."""
    raw = env('PRINTPORT_PUBLIC_URL', 'PRINT_PUBLIC_ORIGIN', default='') or ''
    parts = urlsplit(raw.strip())
    scheme = parts.scheme.lower()
    if scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password \
            or parts.path not in ('', '/') or parts.query or parts.fragment:
        return ''
    try:
        port = parts.port
    except ValueError:
        return ''
    # Browsers send Origin and Host in this normal form: lower-case host, no default port.
    host = parts.hostname.lower()
    host = f'[{host}]' if ':' in host else host
    if port is not None and port != {'http': 80, 'https': 443}[scheme]:
        host += f':{port}'
    return f'{scheme}://{host}'


def origin_ok(headers) -> bool:
    origin = public_origin()
    return bool(origin) and headers.get('origin') == origin and headers.get('x-printport-request') == '1'


def secure_cookies() -> bool:
    return public_origin().startswith('https://')


def trusted_proxies() -> list:
    """Reverse proxies whose X-Forwarded-For is believed (PRINTPORT_TRUSTED_PROXIES, comma-separated
    addresses or CIDRs). Empty by default: the connecting address is the client."""
    import ipaddress
    out = []
    for part in (env('PRINTPORT_TRUSTED_PROXIES', default='') or '').split(','):
        part = part.strip()
        if part:
            out.append(ipaddress.ip_network(part, strict=False))
    return out


def client_address(peer: str | None, forwarded_for: str | None) -> str:
    """The client's address: the peer, or, when the peer is a trusted proxy, the right-most
    X-Forwarded-For entry that is not itself a trusted proxy."""
    import ipaddress
    nets = trusted_proxies()

    def trusted(a: str) -> bool:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            return False
        return any(ip in n for n in nets)
    if not peer or not nets or not trusted(peer):
        return peer or 'unknown'
    for hop in reversed([h.strip() for h in (forwarded_for or '').split(',') if h.strip()]):
        if not trusted(hop):
            try:
                return str(ipaddress.ip_address(hop))
            except ValueError:
                return peer
    return peer


def demo_fixtures() -> bool:
    """Temporary fixture inventory for development and demonstrations only (PRINTPORT_DEMO_FIXTURES=enabled).
    Never on by default: a production installation owns its inventory and fails closed instead."""
    return (env('PRINTPORT_DEMO_FIXTURES', default='') or '').lower() == 'enabled'


def auth_mode() -> str:
    mode = (env('PRINTPORT_AUTH', default='') or '').lower()
    if not mode:
        # Existing deployments configured Authentik without naming a mode.
        mode = 'authentik' if env('PRINTPORT_AUTHENTIK_OUTPOST_URL', 'PRINT_AUTHENTIK_SESSION_URL') else 'local'
    if mode not in AUTH_MODES:
        raise ValueError(f'PRINTPORT_AUTH must be one of {", ".join(AUTH_MODES)}')
    return mode


# No-login mode (PRINTPORT_AUTH=none) serves the web application only to these client networks
# (comma-separated CIDRs). Default: loopback, private LANs and Tailscale. Never the public internet.
DEFAULT_ALLOWED_NETWORKS = ('127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,'
                            '100.64.0.0/10,fc00::/7')


def allowed_networks() -> list:
    import ipaddress
    raw = env('PRINTPORT_ALLOWED_NETWORKS', default='') or DEFAULT_ALLOWED_NETWORKS
    return [ipaddress.ip_network(p.strip(), strict=False) for p in raw.split(',') if p.strip()]


def client_allowed(address: str) -> bool:
    import ipaddress
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in allowed_networks())


def allowed_hosts() -> set[str]:
    """Host header values accepted in no-login mode (the public URL's host plus PRINTPORT_ALLOWED_HOSTS).
    Rejecting other names stops DNS-rebinding pages from reading the application."""
    hosts = {urlsplit(public_origin()).netloc.lower()} if public_origin() else set()
    for h in (env('PRINTPORT_ALLOWED_HOSTS', default='') or '').split(','):
        if h.strip():
            hosts.add(h.strip().lower())
    return hosts


def host_ok(headers) -> bool:
    return (headers.get('host') or '').lower() in allowed_hosts()


def data_dir() -> Path:
    return Path(env('PRINTPORT_DATA_DIR', default='/var/lib/printport'))


def upload_dir() -> str:
    return env('PRINTPORT_UPLOAD_DIR', 'PRINT_UPLOAD_DIR', default=str(data_dir() / 'uploads'))


def secret_key_file() -> str | None:
    """Fernet key protecting stored credentials (AI keys, integration secrets).

    An explicit file (mounted secret) is used as is. Otherwise the key lives in the data
    volume and is created once (0600) on first start, so a new installation needs no setup;
    back it up together with the database, or encrypted credentials cannot be recovered.
    """
    explicit = env('PRINTPORT_SECRET_KEY_FILE', 'PRINT_SECRET_KEY_FILE')
    if explicit:
        return explicit
    if not data_dir().is_dir():
        return None
    path = data_dir() / 'secrets' / 'secret.key'
    if not path.exists():
        try:
            from cryptography.fernet import Fernet
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(Fernet.generate_key())
        except FileExistsError:
            pass
        except OSError:
            return None
    return str(path)


def camera_relay_url() -> str | None:
    """Base URL of the optional go2rtc relay (fixed, operator-configured; never caller-controlled)."""
    raw = env('PRINTPORT_CAMERA_RELAY_URL', default=None)
    if raw is None or raw.lower() in ('off', 'none', 'disabled'):
        return None
    parts = urlsplit(raw)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.query or parts.fragment \
            or '#' in raw:
        raise ValueError('PRINTPORT_CAMERA_RELAY_URL must be a plain http(s) URL (no credentials, query or fragment)')
    return raw.rstrip('/')


def camera_stream() -> str:
    return env('PRINTPORT_CAMERA_STREAM', default='printer')


STARTED_AT = __import__("time").time()


def _image() -> dict:
    """The image reference the deployment started (PRINTPORT_IMAGE, e.g. ``name:tag@sha256:…``).
    Only the repository, tag and digest are kept; anything else in the value is ignored."""
    raw = (os.environ.get('PRINTPORT_IMAGE') or '').strip()
    m = re.fullmatch(r'([a-z0-9][a-z0-9._/-]{0,200})(?::([A-Za-z0-9_][A-Za-z0-9_.-]{0,127}))?(?:@(sha256:[0-9a-f]{64}))?', raw)
    if not raw or not m:
        return {'image': None, 'image_tag': None, 'image_digest': None}
    return {'image': m.group(1), 'image_tag': m.group(2), 'image_digest': m.group(3)}


@lru_cache(maxsize=1)
def build_info() -> dict:
    """Baked into the image at build time (OCI labels mirror these); the image reference and deployment
    time come from the deployment (PRINTPORT_IMAGE, PRINTPORT_DEPLOYED_AT)."""
    return {'version': os.environ.get('PRINTPORT_VERSION', '0.0.0-dev'),
            'commit': os.environ.get('PRINTPORT_COMMIT', 'unknown'),
            'branch': os.environ.get('PRINTPORT_BRANCH') or None,
            'built_at': os.environ.get('PRINTPORT_BUILD_DATE') or None,
            'channel_default': os.environ.get('PRINTPORT_CHANNEL', 'stable'),
            **_image(),
            'deployed_at': (os.environ.get('PRINTPORT_DEPLOYED_AT') or None),
            'started_at': STARTED_AT}
