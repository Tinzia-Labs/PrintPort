"""Browser authentication: a local account store, or an Authentik forward-auth outpost.

``PRINTPORT_AUTH=local`` (default for new installs)
    Accounts live in ``pp_user``; passwords are hashed with scrypt (n=2**15, r=8, p=1)
    and a per-user salt. Sessions are random 256-bit tokens; only their SHA-256 is stored
    (``pp_session``), so a database dump cannot be replayed as a login. Cookies are
    HttpOnly, SameSite=Strict and Secure on HTTPS. Mutations still need the exact public
    origin and ``X-Printport-Request: 1``.

    First administrator: while no account exists, ``/setup`` accepts a one-time setup
    code. The code is written to ``<data dir>/secrets/setup-code`` (mode 0600, never
    logged) or taken from ``PRINTPORT_SETUP_CODE_FILE``; it is deleted once used. The
    ``printport-admin create-admin`` command is the alternative.

``PRINTPORT_AUTH=authentik``
    Behaviour unchanged from early versions: every request's session cookie is verified against the
    fixed, TLS-authenticated Authentik outpost and the administrator group is required.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from services.printport import config, mfa

COOKIE = 'printport_session'
SESSION_TTL = 14 * 86400
IDLE_TTL = 2 * 86400
MIN_PASSWORD = 12
SCRYPT = {'n': 2 ** 15, 'r': 8, 'p': 1, 'maxmem': 64 * 1024 * 1024, 'dklen': 32}
# Password hashing runs off the event loop, one at a time: requests keep being served and a burst of
# sign-in attempts cannot multiply scrypt's memory use.
_KDF = ThreadPoolExecutor(max_workers=1, thread_name_prefix='printport-kdf')
# Failed sign-ins within THROTTLE_WINDOW: (key kind, limit). Per address and per account+address
# stop guessing from one place; the higher per-account limit slows distributed guessing without
# letting a single stranger lock the owner out.
THROTTLE_WINDOW = 900
THROTTLE = {'c': 10, 'uc': 5, 'u': 25}
TICKET_TTL = 300        # seconds to enter the second factor after the password
TICKET_TRIES = 5
ENROL_TTL = 600


async def _kdf(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_KDF, fn, *args)


def credential_generation(password_hash: str) -> str:
    """Changes whenever the account's password is set or reset (by anyone, also printport-admin). Personal AI
    authorizations are bound to it, so resetting someone's password never lets the resetter use their plan."""
    return hashlib.sha256(('printport-credential-generation:' + (password_hash or '')).encode()).hexdigest()[:24]


def public_session_id(digest: str) -> str:
    """A handle for listing and revoking a session that reveals nothing about its token or stored digest."""
    return hashlib.sha256(('printport-session-handle:' + digest).encode()).hexdigest()[:20]


class AuthorizationUnavailable(RuntimeError):
    pass


class Unauthorized(RuntimeError):
    pass


# -- Authentik (forward auth) ----------------------------------------------------------
@dataclass
class AuthentikSessionAuthorizer:
    """Validate the browser session with a fixed, TLS-authenticated outpost.

    Caller-supplied identity headers are never trusted; the outpost validates its session
    and provider policy on every request.
    """
    endpoint: str
    public_origin: str
    admin_group: str
    mode = 'authentik'

    @classmethod
    def from_environment(cls) -> 'AuthentikSessionAuthorizer':
        return cls(config.env('PRINTPORT_AUTHENTIK_OUTPOST_URL', 'PRINT_AUTHENTIK_SESSION_URL', default=''),
                   config.public_origin(), config.env('PRINTPORT_ADMIN_GROUP', 'PRINT_ADMIN_GROUP', default=''))

    async def authorize(self, cookie: str | None, client: httpx.AsyncClient) -> dict:
        endpoint, origin = urlsplit(self.endpoint), urlsplit(self.public_origin)
        if (endpoint.scheme != 'https' or not endpoint.hostname
                or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
                or endpoint.path != '/outpost.goauthentik.io/auth/traefik'
                or origin.scheme != 'https' or not origin.hostname
                or origin.username or origin.password or origin.path not in ('', '/')
                or origin.query or origin.fragment or not self.admin_group):
            raise AuthorizationUnavailable('verified Authentik session authorization is not configured')
        if not cookie:
            raise Unauthorized('missing Authentik session')
        try:
            response = await client.get(self.endpoint, headers={
                'Cookie': cookie, 'X-Forwarded-Host': origin.netloc, 'X-Forwarded-Proto': 'https',
                'X-Forwarded-Uri': '/', 'X-Forwarded-Method': 'GET'}, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise AuthorizationUnavailable('Authentik session verification unavailable') from exc
        if response.status_code not in (200, 204):
            if response.status_code >= 500:
                raise AuthorizationUnavailable('Authentik session verification unavailable')
            raise Unauthorized('Authentik session rejected')
        subject = response.headers.get('X-authentik-uid')
        groups = response.headers.get('X-authentik-groups', '').split('|')
        if not subject or self.admin_group not in groups:
            raise Unauthorized('authenticated administrator required')
        return {'sub': subject, 'groups': groups, 'name': response.headers.get('X-authentik-username') or subject}


# -- Local accounts ---------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return 'scrypt$%d$%d$%d$%s$%s' % (SCRYPT['n'], SCRYPT['r'], SCRYPT['p'],
                                      base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split('$')
        if kind != 'scrypt':
            return False
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              maxmem=SCRYPT['maxmem'], dklen=len(base64.b64decode(digest)))
        return hmac.compare_digest(calc, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def check_password_policy(username: str, password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD or len(password) > 256:
        raise ValueError(f'Use a password of at least {MIN_PASSWORD} characters')
    if password.casefold() == (username or '').casefold():
        raise ValueError('The password must differ from the user name')


def valid_username(username) -> str:
    if not isinstance(username, str):
        raise ValueError('Enter a user name')
    username = username.strip()
    if not 2 <= len(username) <= 64 or not all(c.isalnum() or c in '._-@' for c in username):
        raise ValueError('User names use 2–64 letters, digits and . _ - @')
    return username


_DUMMY_HASH = hash_password('x' * MIN_PASSWORD)   # same cost for unknown users


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _session_id(token: str, purpose: str | None = None) -> str:
    """Stored id of a session. Sessions issued for a purpose (no-login administrator unlock, personal sign-in)
    are bound to it: a token is found only through the cookie it was issued for."""
    return _digest(token) if purpose is None else _digest(f'printport-session-purpose:{purpose}:{token}')


# Audit entries name the client by a reference that is stable for this process but is not its address:
# throttling and sign-in records can be told apart without keeping IP addresses.
_CLIENT_REF_KEY = secrets.token_bytes(32)


def _client_ref(client_key: str | None) -> str:
    return 'client-' + hmac.new(_CLIENT_REF_KEY, (client_key or '').encode(), 'sha256').hexdigest()[:12]


class LocalAuthenticator:
    mode = 'local'

    def __init__(self, engine: AsyncEngine | None):
        self.engine = engine
        self._failures: dict[str, list[float]] = {}
        self._tickets: dict[str, dict] = {}     # sign-in step 2 (in memory; one application process)
        self._pending: dict[str, dict] = {}     # unconfirmed two-factor enrolment secrets (in memory only)
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def _serialize(self, c, name: str) -> None:
        """Within a transaction: one writer at a time for `name`, across processes and authenticator instances.
        PostgreSQL: an advisory lock. SQLite: a no-op write takes the database write lock before anything is read,
        so a second transaction waits and then reads what the first committed (a deferred transaction would read
        first and let both insert)."""
        if self.engine.dialect.name == 'postgresql':
            await c.execute(text('SELECT pg_advisory_xact_lock(hashtext(:n))'), {'n': 'printport.' + name})
        elif self.engine.dialect.name == 'sqlite':
            await c.execute(text('UPDATE pp_user SET id = id WHERE 0'))

    # setup ---------------------------------------------------------------------------
    @staticmethod
    def setup_code_path() -> Path:
        explicit = config.env('PRINTPORT_SETUP_CODE_FILE')
        return Path(explicit) if explicit else config.data_dir() / 'secrets' / 'setup-code'

    async def has_users(self) -> bool:
        if self.engine is None:
            return False
        async with self.engine.connect() as c:
            return bool((await c.execute(text('SELECT COUNT(*) FROM pp_user WHERE disabled = false'))).scalar_one())

    async def ensure_setup_code(self) -> Path | None:
        """Create the one-time code file while no account exists. Returns its path."""
        if self.engine is None or await self.has_users():
            return None
        path = self.setup_code_path()
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as fh:
                fh.write(secrets.token_urlsafe(18) + '\n')
        return path

    def _setup_code(self) -> str | None:
        try:
            return self.setup_code_path().read_text(encoding='utf8').strip() or None
        except OSError:
            return None

    async def setup(self, code: str, username: str, password: str) -> dict:
        async with self._lock('setup'):
            if await self.has_users():
                raise PermissionError('Printport is already set up')
            expected = self._setup_code()
            if not expected or not isinstance(code, str) or not hmac.compare_digest(code.strip(), expected):
                raise PermissionError('The setup code is not correct')
            # first=True re-checks inside the inserting transaction, so exactly one first account can exist
            user = await self.create_user(username, password, 'admin', actor='setup', first=True)
            try:
                self.setup_code_path().unlink()
            except OSError:
                pass
            return user

    # accounts ------------------------------------------------------------------------
    async def create_user(self, username: str, password: str, role: str = 'admin', actor: str = 'system',
                          first: bool = False) -> dict:
        username = valid_username(username)
        check_password_policy(username, password)
        hashed = await _kdf(hash_password, password)
        uid, now = uuid.uuid4().hex, time.time()
        async with self.engine.begin() as c:
            if first:
                await self._serialize(c, 'setup')
                if (await c.execute(text('SELECT 1 FROM pp_user LIMIT 1'))).first():
                    raise PermissionError('Printport is already set up')
            if (await c.execute(text('SELECT 1 FROM pp_user WHERE lower(username) = lower(:u)'), {'u': username})).first():
                raise ValueError('That user name is taken')
            await c.execute(text('INSERT INTO pp_user (id, username, password_hash, role, disabled, created_at, updated_at) '
                                 'VALUES (:i, :u, :h, :r, false, :t, :t)'),
                            {'i': uid, 'u': username, 'h': hashed, 'r': role, 't': now})
            await c.execute(text("INSERT INTO pp_audit (at, actor, action, target, detail) "
                                 "VALUES (:t, :a, 'user.create', :u, '{}')"), {'t': now, 'a': actor, 'u': 'user:' + uid})
        return {'id': uid, 'username': username, 'role': role}

    async def set_password(self, username: str, password: str, actor: str) -> None:
        check_password_policy(username, password)
        hashed = await _kdf(hash_password, password)
        async with self.engine.begin() as c:
            row = (await c.execute(text('SELECT id FROM pp_user WHERE lower(username) = lower(:u)'),
                                   {'u': username})).first()
            if not row:
                raise ValueError('No such user')
            await c.execute(text('UPDATE pp_user SET password_hash = :h, updated_at = :t WHERE id = :i'),
                            {'h': hashed, 't': time.time(), 'i': row[0]})
            await c.execute(text('DELETE FROM pp_session WHERE user_id = :i'), {'i': row[0]})
        self._tickets = {k: v for k, v in self._tickets.items() if v['uid'] != row[0]}
        await self._audit('user.password', 'user:' + row[0], {}, actor=actor or 'system')

    # login ---------------------------------------------------------------------------
    def _throttled(self, key: str) -> bool:
        now = time.time()
        recent = [t for t in self._failures.get(key, []) if now - t < THROTTLE_WINDOW]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return len(recent) >= THROTTLE[key.split(':', 1)[0]]

    async def _audit(self, action: str, target: str | None, detail: dict | None = None, actor: str = 'auth') -> None:
        import json as _json
        async with self.engine.begin() as c:
            await c.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :g, :d)'),
                            {'t': time.time(), 'a': actor, 'x': action, 'g': target, 'd': _json.dumps(detail or {})})

    async def _check_password(self, username: str, password: str, client_key: str) -> dict:
        """The account row for a correct password; throttled and audited. Raises PermissionError."""
        name = (username or '').lower()[:64]
        keys = (f'c:{client_key}', f'uc:{name}|{client_key}', f'u:{name}')
        if any(self._throttled(k) for k in keys):
            await self._audit('auth.login.throttled', None, {'client': _client_ref(client_key)})
            raise PermissionError('Too many attempts. Wait 15 minutes and try again.')
        async with self.engine.connect() as c:
            row = (await c.execute(text('SELECT id, username, password_hash, disabled FROM pp_user WHERE lower(username) = lower(:u)'),
                                   {'u': username or ''})).mappings().first()
        ok = await _kdf(verify_password, password or '', row['password_hash'] if row else _DUMMY_HASH)
        if not row or not ok or row['disabled']:
            self._fail(keys)
            # The attempted name is not recorded (people type passwords into it); a known account is.
            await self._audit('auth.login.failed', 'user:' + row['id'] if row else None,
                              {'client': _client_ref(client_key), 'disabled': bool(row and row['disabled'])})
            raise PermissionError('User name or password is not correct')
        for k in keys[1:]:
            self._failures.pop(k, None)
        return dict(row)

    def _fail(self, keys) -> None:
        for k in keys:
            self._failures.setdefault(k, []).append(time.time())

    async def _issue(self, uid: str, username: str, client_key: str, user_agent: str, how: str, ttl: int = None,
                     gen: str | None = None, purpose: str | None = None) -> str:
        """A new session. `gen` is the credential generation the password was checked against: if the password
        was changed or reset (or the account disabled) in the meantime, no session is created."""
        token, now = secrets.token_urlsafe(32), time.time()
        ttl = ttl or SESSION_TTL
        async with self.engine.begin() as c:
            if gen is not None:
                lock = ' FOR UPDATE' if self.engine.dialect.name == 'postgresql' else ''
                cur = (await c.execute(text('SELECT password_hash, disabled FROM pp_user WHERE id = :u' + lock),
                                       {'u': uid})).mappings().first()
                if not cur or cur['disabled'] or credential_generation(cur['password_hash']) != gen:
                    raise PermissionError('The sign-in expired. Enter your password again.')
            await c.execute(text('DELETE FROM pp_session WHERE expires_at < :t'), {'t': now})
            await c.execute(text('INSERT INTO pp_session (id, user_id, created_at, last_seen_at, expires_at, user_agent) '
                                 'VALUES (:i, :u, :t, :t, :e, :a)'),
                            {'i': _session_id(token, purpose), 'u': uid, 't': now, 'e': now + ttl, 'a': (user_agent or '')[:200]})
            await c.execute(text('UPDATE pp_user SET last_login_at = :t WHERE id = :i'), {'t': now, 'i': uid})
        await self._audit('auth.login', 'user:' + uid, {'client': _client_ref(client_key), 'factor': how}, actor='local:' + username)
        return token

    async def begin_login(self, username: str, password: str, client_key: str, user_agent: str = '') -> dict:
        """Step 1. Without two-factor: a session ({'token'}). With it: a short-lived ticket for step 2."""
        row = await self._check_password(username, password, client_key)
        if await self._mfa_enabled(row['id']):
            ticket = secrets.token_urlsafe(32)
            now = time.time()
            self._tickets = {k: v for k, v in self._tickets.items() if v['exp'] > now}
            self._tickets[_digest(ticket)] = {'uid': row['id'], 'name': row['username'], 'exp': now + TICKET_TTL, 'tries': 0,
                                              'client': client_key, 'gen': credential_generation(row['password_hash'])}
            return {'mfa_required': True, 'ticket': ticket}
        token = await self._issue(row['id'], row['username'], client_key, user_agent, 'password',
                                  gen=credential_generation(row['password_hash']))
        return {'token': token, 'mfa_enroll_required': (await self.policy())['require_mfa']}

    async def finish_login(self, ticket: str, code: str, client_key: str, user_agent: str = '') -> str:
        """Step 2: a code from the authenticator app or an unused recovery code."""
        t = self._tickets.get(_digest(ticket or ''))
        if not t or t['exp'] < time.time():
            raise PermissionError('The sign-in expired. Enter your password again.')
        name = t['name'].lower()
        keys = (f'c:{client_key}', f'uc:{name}|{client_key}', f'u:{name}')
        if any(self._throttled(k) for k in keys):
            await self._audit('auth.login.throttled', 'user:' + t['uid'], {'client': _client_ref(client_key), 'step': 'mfa'})
            raise PermissionError('Too many attempts. Wait 15 minutes and try again.')
        how = await self._second_factor(t['uid'], code, consume=True)
        if not how:
            t['tries'] += 1
            self._fail(keys)
            if t['tries'] >= TICKET_TRIES:
                self._tickets.pop(_digest(ticket), None)
            await self._audit('auth.mfa.failed', 'user:' + t['uid'], {'client': _client_ref(client_key)})
            raise PermissionError('The code is not correct' + ('' if t['tries'] < TICKET_TRIES else '. Enter your password again.'))
        self._tickets.pop(_digest(ticket), None)
        for k in keys[1:]:
            self._failures.pop(k, None)
        return await self._issue(t['uid'], t['name'], client_key, user_agent, how, gen=t['gen'])

    async def login(self, username: str, password: str, client_key: str, user_agent: str = '') -> str:
        """One-step sign-in for accounts without two-factor (setup, tests, the CLI)."""
        out = await self.begin_login(username, password, client_key, user_agent)
        if 'token' not in out:
            raise PermissionError('A two-factor code is required')
        return out['token']

    # two-factor -----------------------------------------------------------------------
    def _fernet(self):
        from services.printport.store import _load_fernet
        path = config.secret_key_file()
        f = _load_fernet(Path(path)) if path else None
        if f is None:
            raise ValueError('Two-factor authentication needs the credential encryption key (PRINTPORT_SECRET_KEY_FILE)')
        return f

    async def _mfa_row(self, uid: str):
        async with self.engine.connect() as c:
            return (await c.execute(text('SELECT secret, enabled, last_counter FROM pp_user_mfa WHERE user_id = :u'),
                                    {'u': uid})).mappings().first()

    async def _mfa_enabled(self, uid: str) -> bool:
        row = await self._mfa_row(uid)
        return bool(row and row['enabled'])

    async def _second_factor(self, uid: str, code: str, consume: bool = True) -> str | None:
        """'totp' or 'recovery' when the code is valid (and marks it used), else None."""
        row = await self._mfa_row(uid)
        if not row or not row['enabled']:
            return None
        if mfa.looks_like_recovery(code):
            async with self.engine.begin() as c:
                n = (await c.execute(text('UPDATE pp_recovery_code SET used_at = :t WHERE id = :i AND user_id = :u AND used_at IS NULL'),
                                     {'t': time.time(), 'i': mfa.recovery_digest(uid, code), 'u': uid})).rowcount
                left = (await c.execute(text('SELECT COUNT(*) FROM pp_recovery_code WHERE user_id = :u AND used_at IS NULL'),
                                        {'u': uid})).scalar_one()
            if n == 1:
                await self._audit('mfa.recovery_used', 'user:' + uid, {'remaining': left}, actor='auth')
                return 'recovery'
            return None
        secret = self._fernet().decrypt(row['secret'].encode()).decode()
        counter = mfa.verify(secret, code, row['last_counter'])
        if counter is None:
            return None
        async with self.engine.begin() as c:   # the same code can never be used twice, even concurrently
            n = (await c.execute(text('UPDATE pp_user_mfa SET last_counter = :n, updated_at = :t WHERE user_id = :u '
                                      'AND (last_counter IS NULL OR last_counter < :n)'),
                                 {'n': counter, 't': time.time(), 'u': uid})).rowcount
        return 'totp' if n == 1 else None

    async def _step_up(self, uid: str, password: str | None = None, code: str | None = None) -> None:
        """Re-confirm the person for a security change: the password and/or a second-factor code."""
        if password is not None:
            async with self.engine.connect() as c:
                h = (await c.execute(text('SELECT password_hash FROM pp_user WHERE id = :u'), {'u': uid})).scalar()
            if not h or not await _kdf(verify_password, password or '', h):
                await self._audit('auth.stepup.failed', 'user:' + uid, {'factor': 'password'})
                raise PermissionError('The password is not correct')
        if code is not None and not await self._second_factor(uid, code):
            await self._audit('auth.stepup.failed', 'user:' + uid, {'factor': 'mfa'})
            raise PermissionError('The two-factor code is not correct')

    async def policy(self) -> dict:
        import json as _json
        async with self.engine.connect() as c:
            v = (await c.execute(text("SELECT value FROM pp_setting WHERE key = 'auth.policy'"))).scalar()
        v = _json.loads(v) if isinstance(v, str) else (v or {})
        return {'require_mfa': bool(v.get('require_mfa'))}

    async def set_policy(self, require_mfa: bool, uid: str, actor: str, password: str, code: str) -> dict:
        if not await self._mfa_enabled(uid):
            raise ValueError('Set up two-factor authentication for your own account first')
        await self._step_up(uid, password, code)
        import json as _json
        async with self.engine.begin() as c:
            await c.execute(text("DELETE FROM pp_setting WHERE key = 'auth.policy'"))
            await c.execute(text("INSERT INTO pp_setting (key, value, updated_at, updated_by) VALUES ('auth.policy', :v, :t, :a)"),
                            {'v': _json.dumps({'require_mfa': bool(require_mfa)}), 't': time.time(), 'a': actor})
        await self._audit('auth.policy', None, {'require_mfa': bool(require_mfa)}, actor=actor)
        return await self.policy()

    async def mfa_status(self, uid: str) -> dict:
        row = await self._mfa_row(uid)
        async with self.engine.connect() as c:
            left = (await c.execute(text('SELECT COUNT(*) FROM pp_recovery_code WHERE user_id = :u AND used_at IS NULL'),
                                    {'u': uid})).scalar_one()
        return {'enabled': bool(row and row['enabled']), 'recovery_codes_left': left if row else 0,
                'required': (await self.policy())['require_mfa'], 'pending': uid in self._pending}

    async def mfa_begin(self, uid: str, username: str, password: str, code: str | None = None) -> dict:
        """Start enrolment: a new secret, kept only in memory until a code from it is confirmed. Replacing an
        active authenticator also needs a code from it (or a recovery code), not only the password."""
        self._fernet()                                   # refuse early when secrets cannot be encrypted
        replacing = await self._mfa_enabled(uid)
        if replacing and not (code or '').strip():
            raise PermissionError('Enter a code from your current authenticator app, or a recovery code')
        await self._step_up(uid, password, code if replacing else None)
        secret = mfa.new_secret()
        self._pending[uid] = {'secret': secret, 'exp': time.time() + ENROL_TTL, 'replaces': replacing}
        issuer = 'Printport'
        host = urlsplit(config.public_origin() or '').hostname
        return {'secret': ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4)),
                'uri': mfa.otpauth_uri(secret, f'{username}@{host}' if host else username, issuer)}

    async def mfa_confirm(self, uid: str, code: str, keep_session: str | None, actor: str) -> list[str]:
        p = self._pending.get(uid)
        if not p or p['exp'] < time.time():
            self._pending.pop(uid, None)
            raise ValueError('Setup expired. Start again.')
        counter = mfa.verify(p['secret'], code)
        if counter is None:
            await self._audit('mfa.enrol.failed', 'user:' + uid, {}, actor=actor)
            raise PermissionError('The code does not match. Check the time on your phone and try again.')
        enc, now = self._fernet().encrypt(p['secret'].encode()).decode(), time.time()
        codes = mfa.new_recovery_codes()
        async with self.engine.begin() as c:
            # Checked and written in one serialized transaction: two overlapping enrolments cannot both see
            # "not enabled" and the second silently replace the first authenticator. PostgreSQL: advisory lock;
            # SQLite: the no-op update takes the database write lock before the read.
            await self._serialize(c, 'mfa:' + uid)
            await c.execute(text('UPDATE pp_user SET id = id WHERE id = :u'), {'u': uid})
            row = (await c.execute(text('SELECT enabled FROM pp_user_mfa WHERE user_id = :u'), {'u': uid})).first()
            replacing = bool(row and row[0])
            if replacing and not p.get('replaces'):
                self._pending.pop(uid, None)
                raise PermissionError('Two-factor authentication was turned on meanwhile. Start again.')
            await c.execute(text('DELETE FROM pp_user_mfa WHERE user_id = :u'), {'u': uid})
            await c.execute(text('INSERT INTO pp_user_mfa (user_id, secret, enabled, last_counter, created_at, enabled_at, updated_at) '
                                 'VALUES (:u, :s, true, :n, :t, :t, :t)'), {'u': uid, 's': enc, 'n': counter, 't': now})
            await c.execute(text('DELETE FROM pp_recovery_code WHERE user_id = :u'), {'u': uid})
            for code_ in codes:
                await c.execute(text('INSERT INTO pp_recovery_code (id, user_id, created_at) VALUES (:i, :u, :t)'),
                                {'i': mfa.recovery_digest(uid, code_), 'u': uid, 't': now})
        self._pending.pop(uid, None)
        await self._audit('mfa.replace' if replacing else 'mfa.enable', 'user:' + uid, {}, actor=actor)
        await self._revoke_others(uid, keep_session, actor, 'mfa change')
        return codes

    async def mfa_disable(self, uid: str, password: str, code: str, keep_session: str | None, actor: str) -> None:
        if (await self.policy())['require_mfa']:
            raise ValueError('Two-factor authentication is required for every account. Set up a new device instead.')
        await self._step_up(uid, password, code)
        await self._delete_mfa(uid)
        await self._audit('mfa.disable', 'user:' + uid, {}, actor=actor)
        await self._revoke_others(uid, keep_session, actor, 'mfa change')

    async def new_recovery_codes(self, uid: str, password: str, code: str, actor: str) -> list[str]:
        await self._step_up(uid, password, code)
        codes, now = mfa.new_recovery_codes(), time.time()
        async with self.engine.begin() as c:
            await c.execute(text('DELETE FROM pp_recovery_code WHERE user_id = :u'), {'u': uid})
            for code_ in codes:
                await c.execute(text('INSERT INTO pp_recovery_code (id, user_id, created_at) VALUES (:i, :u, :t)'),
                                {'i': mfa.recovery_digest(uid, code_), 'u': uid, 't': now})
        await self._audit('mfa.recovery_codes', 'user:' + uid, {'count': len(codes)}, actor=actor)
        return codes

    async def reset_mfa(self, user_id: str, actor: str, actor_uid: str | None = None) -> None:
        """Administrator (or printport-admin) reset of another account's two-factor; all its sessions end."""
        if actor_uid and actor_uid == user_id:
            raise ValueError('Use “Turn off” or “Set up a new device” for your own account')
        async with self.engine.connect() as c:
            await self._user(c, user_id)
        await self._delete_mfa(user_id)
        async with self.engine.begin() as c:
            n = (await c.execute(text('DELETE FROM pp_session WHERE user_id = :u'), {'u': user_id})).rowcount
        self._pending.pop(user_id, None)
        await self._audit('mfa.reset', 'user:' + user_id, {'sessions_ended': n}, actor=actor)

    async def _delete_mfa(self, uid: str) -> None:
        async with self.engine.begin() as c:
            await c.execute(text('DELETE FROM pp_user_mfa WHERE user_id = :u'), {'u': uid})
            await c.execute(text('DELETE FROM pp_recovery_code WHERE user_id = :u'), {'u': uid})

    async def _revoke_others(self, uid: str, keep_handle: str | None, actor: str, why: str) -> int:
        async with self.engine.begin() as c:
            ids = [r[0] for r in (await c.execute(text('SELECT id FROM pp_session WHERE user_id = :u'), {'u': uid})).all()]
            gone = [i for i in ids if public_session_id(i) != keep_handle]
            for i in gone:
                await c.execute(text('DELETE FROM pp_session WHERE id = :i'), {'i': i})
        if gone:
            await self._audit('user.sessions.revoke', 'user:' + uid, {'count': len(gone), 'reason': why}, actor=actor)
        return len(gone)

    async def auth_history(self, limit: int = 50) -> list[dict]:
        import json as _json
        async with self.engine.connect() as c:
            names = {'user:' + r[0]: r[1] for r in (await c.execute(text('SELECT id, username FROM pp_user'))).all()}
            rows = (await c.execute(text(
                "SELECT at, actor, action, target, detail FROM pp_audit WHERE action LIKE 'auth.%' OR action LIKE 'user.%' "
                "OR action LIKE 'mfa.%' ORDER BY at DESC LIMIT :n"), {'n': max(1, min(limit, 200))})).mappings().all()
        out = []
        for r in rows:
            d = r['detail'] if isinstance(r['detail'], dict) else _json.loads(r['detail'] or '{}')
            out.append({'at': r['at'], 'action': r['action'], 'actor': r['actor'], 'account': names.get(r['target'] or ''),
                        'client': d.get('client'), 'detail': {k: v for k, v in d.items() if k in ('factor', 'reason', 'count', 'remaining',
                                                                                                      'require_mfa', 'sessions_ended', 'step')}})
        return out

    async def logout(self, token: str | None, purpose: str | None = None) -> None:
        if token and self.engine is not None:
            async with self.engine.begin() as c:
                await c.execute(text('DELETE FROM pp_session WHERE id = :i'), {'i': _session_id(token, purpose)})

    async def authorize(self, cookie: str | None, client=None, cookie_name: str = None) -> dict:
        if self.engine is None:
            raise AuthorizationUnavailable('Account database unavailable')
        token = _cookie_value(cookie, cookie_name or COOKIE)
        if not token:
            raise Unauthorized('Sign in required')
        now = time.time()
        async with self.engine.begin() as c:
            row = (await c.execute(text(
                'SELECT s.id, s.last_seen_at, s.expires_at, u.id AS uid, u.username, u.role, u.disabled, u.password_hash '
                'FROM pp_session s JOIN pp_user u ON u.id = s.user_id WHERE s.id = :i'),
                {'i': _session_id(token, COOKIE_PURPOSE.get(cookie_name or COOKIE))})).mappings().first()
            if not row or row['disabled'] or row['expires_at'] < now or now - row['last_seen_at'] > IDLE_TTL:
                raise Unauthorized('Session expired')
            if now - row['last_seen_at'] > 300:
                await c.execute(text('UPDATE pp_session SET last_seen_at = :t WHERE id = :i'), {'t': now, 'i': row['id']})
        if row['role'] != 'admin':
            raise Unauthorized('Administrator required')
        has_mfa = await self._mfa_enabled(row['uid'])
        return {'sub': 'local:' + row['username'], 'name': row['username'], 'groups': ['admin'], 'auth': 'local',
                'uid': row['uid'], 'session': public_session_id(row['id']), 'mfa': has_mfa,
                'cred': credential_generation(row['password_hash']),
                'mfa_enroll_required': not has_mfa and (await self.policy())['require_mfa']}

    # account management (administrators; every local account is an administrator) -------
    async def users(self) -> list[dict]:
        now = time.time()
        async with self.engine.connect() as c:
            rows = (await c.execute(text(
                'SELECT u.id, u.username, u.role, u.disabled, u.created_at, u.last_login_at, '
                '(SELECT COUNT(*) FROM pp_user_mfa m WHERE m.user_id = u.id AND m.enabled = true) AS mfa, '
                '(SELECT COUNT(*) FROM pp_session s WHERE s.user_id = u.id AND s.expires_at > :t AND s.last_seen_at > :idle) AS sessions '
                'FROM pp_user u ORDER BY lower(u.username)'), {'t': now, 'idle': now - IDLE_TTL})).mappings().all()
        return [dict(r) | {'disabled': bool(r['disabled']), 'mfa': bool(r['mfa'])} for r in rows]

    async def _user(self, c, user_id: str):
        row = (await c.execute(text('SELECT id, username, role, disabled FROM pp_user WHERE id = :i'), {'i': user_id})).mappings().first()
        if not row:
            raise LookupError('No such user')
        return row

    async def set_disabled(self, user_id: str, disabled: bool, actor: str) -> None:
        async with self._lock('admins'), self.engine.begin() as c:
            await self._serialize(c, 'admins')      # the last-administrator check and the update are one step
            row = await self._user(c, user_id)
            if disabled:
                if actor == 'local:' + row['username']:
                    raise ValueError('You cannot disable your own account')
                active = (await c.execute(text("SELECT COUNT(*) FROM pp_user WHERE disabled = false AND role = 'admin' AND id != :i"),
                                          {'i': user_id})).scalar_one()
                if not active:
                    raise ValueError('At least one active administrator must remain')
                await c.execute(text('DELETE FROM pp_session WHERE user_id = :i'), {'i': user_id})
            await c.execute(text('UPDATE pp_user SET disabled = :d, updated_at = :t WHERE id = :i'),
                            {'d': bool(disabled), 't': time.time(), 'i': user_id})
        await self._audit('user.disable' if disabled else 'user.enable', 'user:' + user_id, {}, actor=actor)

    async def reset_password(self, user_id: str, password: str, actor: str) -> None:
        async with self.engine.connect() as c:
            row = await self._user(c, user_id)
        await self.set_password(row['username'], password, actor)

    async def change_own_password(self, user_id: str, current: str, password: str) -> str:
        async with self.engine.connect() as c:
            row = (await c.execute(text('SELECT username, password_hash FROM pp_user WHERE id = :i AND disabled = false'),
                                   {'i': user_id})).mappings().first()
        if not row or not await _kdf(verify_password, current or '', row['password_hash']):
            raise PermissionError('The current password is not correct')
        if current == password:
            raise ValueError('Choose a password different from the current one')
        await self.set_password(row['username'], password, 'local:' + row['username'])
        return row['username']

    async def sessions(self, user_id: str, current: str | None = None) -> list[dict]:
        now = time.time()
        async with self.engine.connect() as c:
            rows = (await c.execute(text('SELECT id, created_at, last_seen_at, expires_at, user_agent FROM pp_session '
                                         'WHERE user_id = :u AND expires_at > :t AND last_seen_at > :idle ORDER BY last_seen_at DESC'),
                                    {'u': user_id, 't': now, 'idle': now - IDLE_TTL})).mappings().all()
        return [{'id': public_session_id(r['id']), 'created_at': r['created_at'], 'last_seen_at': r['last_seen_at'],
                 'expires_at': min(r['expires_at'], r['last_seen_at'] + IDLE_TTL), 'user_agent': r['user_agent'] or '',
                 'current': public_session_id(r['id']) == current} for r in rows]

    async def revoke_sessions(self, user_id: str, actor: str, handle: str | None = None) -> int:
        """End one session (by its public handle) or all of a user's sessions."""
        async with self.engine.begin() as c:
            ids = [r[0] for r in (await c.execute(text('SELECT id FROM pp_session WHERE user_id = :u'), {'u': user_id})).all()]
            ids = [i for i in ids if handle is None or public_session_id(i) == handle]
            for i in ids:
                await c.execute(text('DELETE FROM pp_session WHERE id = :i'), {'i': i})
        if ids:
            await self._audit('user.sessions.revoke', 'user:' + user_id, {'count': len(ids)}, actor=actor)
        return len(ids)


def _cookie_value(header: str | None, name: str) -> str | None:
    for part in (header or '').split(';'):
        key, _, value = part.strip().partition('=')
        if key == name and value:
            return value
    return None


def session_cookie(token: str, max_age: int = SESSION_TTL, name: str = None) -> str:
    attrs = [f'{name or COOKIE}={token}', 'Path=/', 'HttpOnly', 'SameSite=Strict', f'Max-Age={max_age}']
    if config.secure_cookies():
        attrs.append('Secure')
    return '; '.join(attrs)


# -- no-login mode -----------------------------------------------------------------------------
ADMIN_COOKIE = 'printport_admin'
UNLOCK_TTL = 900
PERSONAL_COOKIE = 'printport_person'     # no-login mode: personal sign-in for the person's own AI authorizations
COOKIE_PURPOSE = {ADMIN_COOKIE: 'unlock', PERSONAL_COOKIE: 'personal'}   # sessions are bound to the cookie they were issued for
PERSONAL_TTL = 12 * 3600
NOLOGIN_PRINCIPAL = {'sub': 'nologin', 'name': 'Printport', 'groups': ['admin'], 'auth': 'none'}

# Operations that create or change credentials, spend money or change what software runs. In no-login
# mode they need an administrator unlock when at least one local administrator account exists (the
# optional "administrator lock"); without one they are open to the approved networks like everything else.
SENSITIVE = (
    ('POST', r'/api/tokens'), ('DELETE', r'/api/tokens/[^/]+'),
    ('POST', r'/api/ai/providers'), ('PATCH', r'/api/ai/providers/[^/]+'), ('DELETE', r'/api/ai/providers/[^/]+'),
    ('POST', r'/api/ai/providers/[^/]+/chatgpt/(start|credential|disconnect)'), ('POST', r'/api/ai/chatgpt/complete'),
    ('PUT', r'/api/ai/routing'), ('PUT', r'/api/system/updates/channel'),
)


def is_sensitive(method: str, path: str) -> bool:
    import re
    return any(method == m and re.fullmatch(rx, path) for m, rx in SENSITIVE)


class NoLoginAuthorizer:
    """PRINTPORT_AUTH=none: the web application opens without sign-in on approved networks. Local accounts
    (and their TOTP) stay available only as the optional administrator lock for sensitive operations."""

    def __init__(self, engine: AsyncEngine | None):
        self.engine = engine
        self.local = LocalAuthenticator(engine) if engine is not None else None

    async def authorize(self, cookie: str | None, client=None) -> dict:
        return dict(NOLOGIN_PRINCIPAL)

    async def lock_enabled(self) -> bool:
        if self.local is None:
            return False
        try:
            return await self.local.has_users()
        except Exception:
            return True                      # fail closed: cannot tell, so require the unlock

    async def unlocked_by(self, cookie: str | None) -> dict | None:
        if self.local is None:
            return None
        try:
            return await self.local.authorize(cookie, cookie_name=ADMIN_COOKIE)
        except (Unauthorized, AuthorizationUnavailable):
            return None

    async def unlock(self, username: str, password: str, code: str, client_key: str, user_agent: str = '',
                     purpose: str = 'unlock') -> str:
        """Password (and the second factor, when the account has one) for a short administrator unlock, or with
        purpose='personal' for a personal sign-in: proves who is using this browser so their own AI
        authorizations (a ChatGPT plan) can be used. A personal sign-in grants no administration."""
        if self.local is None:
            raise PermissionError('No local accounts')
        row = await self.local._check_password(username, password, client_key)
        gen = credential_generation(row['password_hash'])
        if await self.local._mfa_enabled(row['id']):
            if not await self.local._second_factor(row['id'], code):
                await self.local._audit('auth.mfa.failed', 'user:' + row['id'], {'client': _client_ref(client_key), 'step': purpose})
                raise PermissionError('The two-factor code is not correct')
        ttl = PERSONAL_TTL if purpose == 'personal' else UNLOCK_TTL
        token = await self.local._issue(row['id'], row['username'], client_key, user_agent, purpose, ttl=ttl, gen=gen,
                                        purpose=COOKIE_PURPOSE[PERSONAL_COOKIE if purpose == 'personal' else ADMIN_COOKIE])
        await self.local._audit('auth.' + purpose, 'user:' + row['id'], {'client': _client_ref(client_key)},
                                actor='local:' + row['username'])
        return token

    async def personal(self, cookie: str | None) -> dict | None:
        if self.local is None:
            return None
        try:
            return await self.local.authorize(cookie, cookie_name=PERSONAL_COOKIE)
        except (Unauthorized, AuthorizationUnavailable):
            return None

    async def end_personal(self, cookie: str | None) -> None:
        if self.local is not None:
            await self.local.logout(_cookie_value(cookie, PERSONAL_COOKIE), COOKIE_PURPOSE[PERSONAL_COOKIE])


def make_authorizer(engine: AsyncEngine | None):
    mode = config.auth_mode()
    if mode == 'authentik':
        return AuthentikSessionAuthorizer.from_environment()
    return NoLoginAuthorizer(engine) if mode == 'none' else LocalAuthenticator(engine)
