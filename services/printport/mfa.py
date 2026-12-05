"""Time-based one-time passwords (RFC 6238, the scheme every authenticator app supports) and recovery codes.

TOTP: HMAC-SHA1, 6 digits, 30-second steps, 160-bit secrets; a code is accepted one step early or late
(clock drift) and never twice (the last used step is stored). Secrets are encrypted at rest by the caller.

Recovery codes: 10 single-use codes of 80 random bits (XXXX-XXXX-XXXX-XXXX, Crockford-style alphabet
without ambiguous characters). Only a keyed SHA-256 of each code is stored; with 80 bits of entropy an
offline search of a database dump is infeasible, so a slow hash is not needed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

DIGITS = 6
STEP = 30
DRIFT = 1
RECOVERY_CODES = 10
_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'   # 32 symbols: 5 bits each, no 0/O/1/I


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')


def _key(secret: str) -> bytes:
    s = secret.strip().replace(' ', '').upper()
    return base64.b32decode(s + '=' * (-len(s) % 8))


def code_at(secret: str, counter: int, digits: int = DIGITS) -> str:
    mac = hmac.new(_key(secret), struct.pack('>Q', counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    value = struct.unpack('>I', mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** digits).zfill(digits)


def verify(secret: str, code: str, last_counter: int | None = None, now: float | None = None) -> int | None:
    """The matching time step, or None. Steps at or before ``last_counter`` are refused (no replay)."""
    code = ''.join(ch for ch in str(code or '') if ch in '0123456789')   # ASCII digits only
    if len(code) != DIGITS:
        return None
    current = int((time.time() if now is None else now) // STEP)
    for counter in range(current - DRIFT, current + DRIFT + 1):
        if last_counter is not None and counter <= last_counter:
            continue
        if hmac.compare_digest(code_at(secret, counter), code):
            return counter
    return None


def otpauth_uri(secret: str, account: str, issuer: str = 'Printport') -> str:
    label = quote(f'{issuer}:{account}', safe='')
    return f'otpauth://totp/{label}?' + urlencode({'secret': secret, 'issuer': issuer, 'algorithm': 'SHA1',
                                                    'digits': DIGITS, 'period': STEP})


def new_recovery_codes(n: int = RECOVERY_CODES) -> list[str]:
    out = []
    for _ in range(n):
        raw = ''.join(secrets.choice(_ALPHABET) for _ in range(16))
        out.append('-'.join(raw[i:i + 4] for i in range(0, 16, 4)))
    return out


def normalize_recovery(code: str) -> str:
    return ''.join(ch for ch in str(code or '').upper() if ch.isalnum())


def recovery_digest(user_id: str, code: str) -> str:
    return hmac.new(('printport-recovery:' + user_id).encode(), normalize_recovery(code).encode(), hashlib.sha256).hexdigest()


def looks_like_recovery(code: str) -> bool:
    return len(normalize_recovery(code)) == 16
