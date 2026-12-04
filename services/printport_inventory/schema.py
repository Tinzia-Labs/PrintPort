"""Printport extension schema, alongside the upstream Spoolman-compatible tables.

Upstream tables (vendor, filament, spool, setting, *_field, tag) are owned by the
vendored upstream Alembic migrations and stay byte-compatible with Spoolman 0.27.1,
so IDs, weights, extra fields and tag links survive migration unchanged.

Everything Printport adds lives in ``pp_*`` tables managed by the small versioned
runner below (tracked in ``pp_schema_version``). Shared product information stays
on ``filament`` (+ ``pp_filament_spec``); physical spools stay on ``spool``.
"""
from __future__ import annotations

import time

from sqlalchemy import (JSON, BigInteger, Boolean, Column, Float, ForeignKey, Index, Integer, LargeBinary, MetaData,
                        String, Table, Text, UniqueConstraint, inspect, text)
from sqlalchemy.engine import Connection

metadata = MetaData()
FK_FIL = dict(ondelete='CASCADE')
# Reference stubs so foreign keys resolve; these upstream tables are never created here.
UPSTREAM_REFS = {'filament', 'spool'}
Table('filament', metadata, Column('id', Integer, primary_key=True))
Table('spool', metadata, Column('id', Integer, primary_key=True))


def _ts():
    return Column('created_at', Float, nullable=False, default=time.time)


pp_authority = Table(
    'pp_authority', metadata,
    Column('id', Integer, primary_key=True),          # always 1
    Column('mode', String(16), nullable=False),        # shadow | printport | retired
    Column('source', String(200)),                     # description of the migrated source
    Column('source_fingerprint', String(64)),
    Column('migrated_at', Float),
    Column('changed_at', Float, nullable=False),
    Column('note', Text))

pp_filament_spec = Table(
    'pp_filament_spec', metadata,
    Column('filament_id', Integer, ForeignKey('filament.id', **FK_FIL), primary_key=True),
    Column('color_name', String(80)), Column('finish', String(40)), Column('product_url', String(500)),
    Column('specs', JSON, nullable=False, default=dict),      # temps, speeds, drying, hardness, …
    Column('provenance', JSON, nullable=False, default=dict),  # field -> {source,url,retrieved_at,confidence}
    Column('locks', JSON, nullable=False, default=list),
    Column('updated_at', Float, nullable=False, default=time.time))

pp_barcode = Table(
    'pp_barcode', metadata,
    Column('code', String(128), primary_key=True),
    Column('filament_id', Integer, ForeignKey('filament.id', **FK_FIL), nullable=False),
    Column('symbology', String(20)), Column('source', String(40), nullable=False), _ts())

pp_image = Table(
    'pp_image', metadata,
    Column('id', String(32), primary_key=True),
    Column('sha256', String(64), nullable=False, unique=True),
    Column('kind', String(20), nullable=False),               # product | label_photo | spool_photo | asset
    Column('filament_id', Integer, ForeignKey('filament.id', ondelete='SET NULL')),
    Column('spool_id', Integer, ForeignKey('spool.id', ondelete='SET NULL')),
    Column('mime', String(40), nullable=False), Column('size', Integer, nullable=False),
    Column('width', Integer), Column('height', Integer),
    Column('source', String(500)), Column('license', String(120)), Column('actor', String(120)), _ts())

pp_printer = Table(
    'pp_printer', metadata,
    Column('id', String(32), primary_key=True),
    Column('name', String(120), nullable=False), Column('manufacturer', String(80)), Column('model', String(80)),
    Column('hostname', String(120)), Column('address', String(200)),
    Column('adapter', String(40), nullable=False),
    Column('capabilities', JSON, nullable=False, default=dict),
    Column('config', JSON, nullable=False, default=dict),     # never credentials (pp_secret)
    Column('enabled', Boolean, nullable=False, default=True),
    Column('feeders', JSON, nullable=False, server_default='[]'),  # declared filament systems (v2)
    _ts(), Column('updated_at', Float, nullable=False, default=time.time),
    UniqueConstraint('adapter', 'address'))

pp_feeder = Table(
    'pp_feeder', metadata,
    Column('id', String(32), primary_key=True),
    Column('printer_id', String(32), ForeignKey('pp_printer.id', ondelete='CASCADE'), nullable=False),
    Column('kind', String(40), nullable=False),               # creality-cfs | bambu-ams | prusa-mmu | anycubic-ace | boxturtle | afc | happy-hare | external
    Column('name', String(80), nullable=False), Column('unit_index', Integer, nullable=False, default=0),
    Column('capabilities', JSON, nullable=False, default=dict), _ts())

pp_slot = Table(
    'pp_slot', metadata,
    Column('id', String(32), primary_key=True),
    Column('feeder_id', String(32), ForeignKey('pp_feeder.id', ondelete='CASCADE'), nullable=False),
    Column('label', String(20), nullable=False), Column('position', Integer, nullable=False),
    UniqueConstraint('feeder_id', 'label'))

pp_slot_assignment = Table(
    'pp_slot_assignment', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('slot_id', String(32), ForeignKey('pp_slot.id', ondelete='CASCADE'), nullable=False),
    Column('spool_id', Integer, ForeignKey('spool.id', ondelete='CASCADE'), nullable=False),
    Column('assigned_at', Float, nullable=False), Column('unassigned_at', Float),
    Column('source', String(40), nullable=False), Column('actor', String(120)),
    Index('pp_slot_assignment_open', 'slot_id', 'unassigned_at'))

pp_profile = Table(
    'pp_profile', metadata,
    Column('id', String(32), primary_key=True),
    Column('name', String(120), nullable=False),
    Column('filament_id', Integer, ForeignKey('filament.id', ondelete='SET NULL')),
    Column('printer_id', String(32), ForeignKey('pp_printer.id', ondelete='SET NULL')),
    Column('printer_model', String(80)), Column('nozzle', String(20)), Column('plate', String(40)),
    Column('firmware', String(40)), Column('state', String(20), nullable=False, default='draft'),
    Column('favorite', Boolean, nullable=False, default=False), Column('version', Integer, nullable=False, default=1),
    Column('settings', JSON, nullable=False, default=dict), Column('provenance', JSON, nullable=False, default=dict),
    Column('locks', JSON, nullable=False, default=list),
    # machine | filament | process (v6; older rows are filament profiles)
    Column('kind', String(20), nullable=False, default='filament', server_default='filament'),
    _ts(), Column('updated_at', Float, nullable=False, default=time.time))

pp_profile_version = Table(
    'pp_profile_version', metadata,
    Column('profile_id', String(32), ForeignKey('pp_profile.id', ondelete='CASCADE'), primary_key=True),
    Column('version', Integer, primary_key=True),
    Column('snapshot', JSON, nullable=False), Column('actor', String(120)), _ts())

pp_calibration = Table(
    'pp_calibration', metadata,
    Column('id', String(32), primary_key=True),
    Column('profile_id', String(32), ForeignKey('pp_profile.id', ondelete='CASCADE')),
    Column('spool_id', Integer, ForeignKey('spool.id', ondelete='SET NULL')),
    Column('kind', String(40), nullable=False),               # flow | pressure_advance | temperature | retraction | max_volumetric | …
    Column('inputs', JSON, nullable=False, default=dict), Column('result', JSON, nullable=False, default=dict),
    Column('notes', Text), Column('actor', String(120)), _ts())

pp_label_template = Table(
    'pp_label_template', metadata,
    Column('id', String(32), primary_key=True), Column('name', String(80), nullable=False),
    Column('settings', JSON, nullable=False), Column('is_default', Boolean, nullable=False, default=False),
    _ts(), Column('updated_at', Float, nullable=False, default=time.time))

pp_label_print = Table(
    'pp_label_print', metadata,
    Column('id', String(32), primary_key=True), Column('at', Float, nullable=False),
    Column('spool_ids', JSON, nullable=False), Column('template', String(80)), Column('size', String(40)),
    Column('mode', String(20)), Column('status', String(20), nullable=False, default='requested'),
    Column('actor', String(120)))

pp_print_job = Table(
    'pp_print_job', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('printer_id', String(32), ForeignKey('pp_printer.id', ondelete='SET NULL')),
    Column('external_id', String(120), nullable=False),        # adapter-stable job identity
    Column('filename', String(300)), Column('status', String(20)),
    Column('started_at', Float), Column('finished_at', Float), Column('duration_s', Float),
    Column('filament_used_mm', Float), Column('source', String(40), nullable=False),
    Column('data', JSON, nullable=False, default=dict), _ts(),
    UniqueConstraint('printer_id', 'external_id'))

pp_usage_event = Table(
    'pp_usage_event', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('event_uid', String(128), nullable=False, unique=True),   # durable idempotency key
    Column('spool_id', Integer, ForeignKey('spool.id', ondelete='RESTRICT'), nullable=False),
    Column('job_id', Integer, ForeignKey('pp_print_job.id', ondelete='SET NULL')),
    Column('kind', String(20), nullable=False),               # print | manual | correction | reversal
    Column('weight_g', Float), Column('length_mm', Float),
    Column('state', String(20), nullable=False),              # proposed | applied | rejected | reversed
    Column('reverses_id', Integer, ForeignKey('pp_usage_event.id')),
    Column('applied_at', Float), Column('actor', String(120)), Column('source', String(40), nullable=False),
    Column('data', JSON, nullable=False, default=dict), _ts(),
    Index('pp_usage_event_spool', 'spool_id', 'state'))

pp_ai_result = Table(
    'pp_ai_result', metadata,
    Column('id', String(32), primary_key=True), Column('kind', String(20), nullable=False),
    Column('input_hash', String(64), nullable=False), Column('provider', String(80)), Column('model', String(128)),
    Column('result', JSON, nullable=False), Column('sources', JSON, nullable=False, default=list),
    Column('status', String(20), nullable=False, default='proposed'), Column('actor', String(120)), _ts(),
    Index('pp_ai_result_input', 'kind', 'input_hash'))

pp_ai_request = Table(
    # One row per AI attempt (including cache hits and fallbacks): timing, outcome, tokens. No inputs or outputs.
    'pp_ai_request', metadata,
    Column('id', String(32), primary_key=True), Column('at', Float, nullable=False),
    Column('run_id', String(32), nullable=False), Column('task', String(20), nullable=False),
    Column('provider_id', String(32)), Column('provider', String(80)), Column('kind', String(40)),
    Column('billing', String(20)), Column('model', String(128)), Column('attempt', Integer, nullable=False, default=0),
    Column('ok', Boolean, nullable=False), Column('cached', Boolean, nullable=False, default=False),
    Column('status', Integer), Column('code', String(80)), Column('error', String(300)),
    Column('elapsed_ms', Integer), Column('input_tokens', Integer), Column('output_tokens', Integer),
    Column('request_id', String(120)), Column('actor', String(120)),
    Index('pp_ai_request_at', 'at'), Index('pp_ai_request_provider', 'provider_id', 'at'))

pp_integration = Table(
    'pp_integration', metadata,
    Column('id', String(32), primary_key=True), Column('kind', String(40), nullable=False),
    Column('name', String(80), nullable=False), Column('config', JSON, nullable=False, default=dict),
    Column('enabled', Boolean, nullable=False, default=True),
    _ts(), Column('updated_at', Float, nullable=False, default=time.time))

pp_secret = Table(
    'pp_secret', metadata,
    Column('name', String(120), primary_key=True), Column('ciphertext', LargeBinary, nullable=False),
    Column('updated_at', Float, nullable=False), Column('updated_by', String(120)))

pp_setting = Table(
    'pp_setting', metadata,
    Column('key', String(64), primary_key=True), Column('value', JSON, nullable=False),
    Column('updated_at', Float, nullable=False), Column('updated_by', String(120)))

pp_preference = Table(
    'pp_preference', metadata,
    Column('user_sub', String(120), primary_key=True), Column('key', String(64), primary_key=True),
    Column('value', JSON, nullable=False), Column('updated_at', Float, nullable=False))

pp_api_token = Table(
    'pp_api_token', metadata,
    Column('id', String(32), primary_key=True), Column('name', String(80), nullable=False),
    Column('token_hash', String(64), nullable=False, unique=True),   # sha256 of the token; token shown once
    Column('scopes', JSON, nullable=False), Column('created_by', String(120)), _ts(),
    Column('last_used_at', Float), Column('expires_at', Float), Column('revoked_at', Float))

pp_audit = Table(
    'pp_audit', metadata,
    Column('id', BigInteger().with_variant(Integer, 'sqlite'), primary_key=True, autoincrement=True),
    Column('at', Float, nullable=False), Column('actor', String(120)), Column('action', String(80), nullable=False),
    Column('target', String(200)), Column('detail', JSON, nullable=False, default=dict))

# -- v2: native printer state, event history and the registration journal ----------
pp_slot_state = Table(
    'pp_slot_state', metadata,
    Column('slot_id', String(32), ForeignKey('pp_slot.id', ondelete='CASCADE'), primary_key=True),
    Column('identity', String(200)),                    # material code | color | empty (no tag payloads)
    Column('observation', JSON, nullable=False, default=dict),
    Column('observed_at', Float, nullable=False),
    Column('changed_at', Float),                        # identity last changed
    Column('acknowledged_at', Float))                   # person confirmed the assignment after a change

pp_event = Table(
    'pp_event', metadata,
    Column('id', BigInteger().with_variant(Integer, 'sqlite'), primary_key=True, autoincrement=True),
    Column('printer_id', String(32), ForeignKey('pp_printer.id', ondelete='SET NULL')),
    Column('kind', String(40), nullable=False),        # slot.changed | slot.assigned | slot.unassigned | job.recorded | import
    Column('slot_label', String(20)), Column('spool_id', Integer),
    Column('data', JSON, nullable=False, default=dict), Column('actor', String(120)),
    Column('at', Float, nullable=False),
    Index('pp_event_printer_at', 'printer_id', 'at'))

pp_registration = Table(
    'pp_registration', metadata,
    Column('request_id', String(80), primary_key=True), Column('status', String(30), nullable=False),
    Column('quantity', Integer, nullable=False), Column('payload', JSON, nullable=False),
    Column('spoolman_filament_id', Integer), Column('spoolman_spool_ids', JSON, nullable=False, server_default='[]'),
    Column('error', Text), Column('actor', String(120)),
    Column('created_at', Float, nullable=False), Column('updated_at', Float, nullable=False))

# -- v3: local accounts, sessions and schema compatibility metadata ---------------------
pp_user = Table(
    'pp_user', metadata,
    Column('id', String(32), primary_key=True), Column('username', String(64), nullable=False),
    Column('password_hash', String(200), nullable=False), Column('role', String(20), nullable=False),
    Column('disabled', Boolean, nullable=False, default=False), Column('last_login_at', Float),
    _ts(), Column('updated_at', Float, nullable=False, default=time.time),
    Index('pp_user_name', text('lower(username)'), unique=True))

pp_session = Table(
    'pp_session', metadata,
    Column('id', String(64), primary_key=True),                 # sha256(token); the token itself is never stored
    Column('user_id', String(32), ForeignKey('pp_user.id', ondelete='CASCADE'), nullable=False),
    Column('created_at', Float, nullable=False), Column('last_seen_at', Float, nullable=False),
    Column('expires_at', Float, nullable=False), Column('user_agent', String(200)),
    Index('pp_session_user', 'user_id'))

# -- v7: two-factor authentication (TOTP) -------------------------------------------------
pp_user_mfa = Table(
    'pp_user_mfa', metadata,
    Column('user_id', String(32), ForeignKey('pp_user.id', ondelete='CASCADE'), primary_key=True),
    Column('secret', Text, nullable=False),                    # Fernet ciphertext of the base32 TOTP secret
    Column('enabled', Boolean, nullable=False, default=False),  # false while enrolment is unconfirmed
    Column('last_counter', BigInteger), Column('created_at', Float, nullable=False), Column('enabled_at', Float),
    Column('updated_at', Float, nullable=False))

pp_recovery_code = Table(
    'pp_recovery_code', metadata,
    Column('id', String(64), primary_key=True),                 # keyed SHA-256 of the code; the code is never stored
    Column('user_id', String(32), ForeignKey('pp_user.id', ondelete='CASCADE'), nullable=False),
    Column('created_at', Float, nullable=False), Column('used_at', Float),
    Index('pp_recovery_code_user', 'user_id'))

# -- v5: filament-unit environment history -----------------------------------------------
pp_environment_sample = Table(
    # Enclosure temperature / humidity of a filament unit (CFS, AMS, ...), not the printer chamber.
    'pp_environment_sample', metadata,
    Column('id', BigInteger().with_variant(Integer, 'sqlite'), primary_key=True, autoincrement=True),
    Column('printer_id', String(32), ForeignKey('pp_printer.id', ondelete='CASCADE'), nullable=False),
    Column('unit_key', String(60), nullable=False),        # feeder kind:unit_index, e.g. creality-cfs:0
    Column('unit_name', String(60)), Column('at', Float, nullable=False),
    Column('temperature_c', Float), Column('humidity_pct', Float), Column('humidity_index', Float),
    Index('pp_environment_sample_unit_at', 'printer_id', 'unit_key', 'at'),
    Index('pp_environment_sample_at', 'at'))

pp_schema_meta = Table(
    'pp_schema_meta', metadata,
    Column('key', String(64), primary_key=True), Column('value', String(200), nullable=False))

pp_schema_version = Table(
    'pp_schema_version', metadata,
    Column('version', Integer, primary_key=True), Column('name', String(120), nullable=False),
    Column('applied_at', Float, nullable=False))


def _v1(conn: Connection) -> None:
    metadata.create_all(conn, tables=[t for t in metadata.sorted_tables
                                     if t.name != 'pp_schema_version' and t.name not in UPSTREAM_REFS])


def _v2(conn: Connection) -> None:
    for table in (pp_slot_state, pp_event, pp_registration):
        table.create(conn, checkfirst=True)
    cols = {c['name'] for c in inspect(conn).get_columns('pp_printer')}
    if 'feeders' not in cols:
        conn.execute(text("ALTER TABLE pp_printer ADD COLUMN feeders JSON NOT NULL DEFAULT '[]'"))


def _v3(conn: Connection) -> None:
    for table in (pp_user, pp_session, pp_schema_meta):
        table.create(conn, checkfirst=True)


def _v4(conn: Connection) -> None:
    pp_ai_request.create(conn, checkfirst=True)


def _v5(conn: Connection) -> None:
    pp_environment_sample.create(conn, checkfirst=True)


def _v6(conn: Connection) -> None:
    cols = {c['name'] for c in inspect(conn).get_columns('pp_profile')}
    if 'kind' not in cols:
        conn.execute(text("ALTER TABLE pp_profile ADD COLUMN kind VARCHAR(20) NOT NULL DEFAULT 'filament'"))


# (version, name, function, compatible_from). ``compatible_from`` is the oldest application
# schema that still works on a database at this version: additive migrations keep it, a
# breaking one raises it. It is stored in the database so an older image can decide
# whether a rollback is safe without knowing about newer migrations.
def _v7(conn: Connection) -> None:
    for table in (pp_user_mfa, pp_recovery_code):
        table.create(conn, checkfirst=True)


MIGRATIONS = [(1, 'printport extension schema', _v1, 1),
              (2, 'printer state, events, registration journal', _v2, 1),
              (3, 'local accounts, sessions, schema compatibility', _v3, 2),
              (4, 'AI request history', _v4, 2),
              (5, 'filament unit environment history', _v5, 2),
              (6, 'profile types (machine, filament, process)', _v6, 2),
              (7, 'two-factor authentication (TOTP, recovery codes)', _v7, 2)]


def compatibility(conn: Connection) -> dict:
    current = conn.execute(text('SELECT COALESCE(MAX(version), 0) FROM pp_schema_version')).scalar_one()
    floor = None
    if inspect(conn).has_table('pp_schema_meta'):
        floor = conn.execute(text("SELECT value FROM pp_schema_meta WHERE key = 'compatible_from'")).scalar()
    return {'version': current, 'compatible_from': int(floor) if floor else current,
            'supported': max(m[0] for m in MIGRATIONS)}


def migrate(conn: Connection) -> int:
    """Apply pending pp_* migrations inside the caller's transaction.

    A database newer than this application is accepted only when its recorded
    ``compatible_from`` is at or below this application's schema (rollback window).
    """
    if not inspect(conn).has_table('filament'):
        raise RuntimeError('Upstream inventory schema missing; run upstream migrations first')
    pp_schema_version.create(conn, checkfirst=True)
    known = max(m[0] for m in MIGRATIONS)
    info = compatibility(conn)
    current = info['version']
    if current > known:
        if info['compatible_from'] > known:
            raise RuntimeError(f'Printport schema {current} needs application schema {info["compatible_from"]} or newer '
                               f'(this application supports {known}); restore the pre-upgrade backup to roll back')
        return current
    for version, name, fn, compat in MIGRATIONS:
        if version > current:
            fn(conn)
            conn.execute(pp_schema_version.insert().values(version=version, name=name, applied_at=time.time()))
            current = version
    if inspect(conn).has_table('pp_schema_meta'):
        floor = max(m[3] for m in MIGRATIONS if m[0] <= current)
        conn.execute(text("DELETE FROM pp_schema_meta WHERE key = 'compatible_from'"))
        conn.execute(text("INSERT INTO pp_schema_meta (key, value) VALUES ('compatible_from', :v)"), {'v': str(floor)})
    return current
