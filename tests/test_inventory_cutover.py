"""After cutover: Printport's native engine is the inventory of record.

Covers the UI paths (register, edit, archive, conflict), consumption through the ledger
(manual vs automated, idempotency, corrections), deletion restrictions, concurrency,
restart persistence, rollback (authority retired) and the legacy Spoolman address.
"""
import asyncio
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import engine as eng
from services.printport_inventory import migrate
from services.printport import legacy
from services.printport.native import Native, current_user
from services.printport.app import app
from tests.test_inventory_migrate import SEED, upstream_only
from tests.test_native_integration import ENV, ORIGIN, WRITE


async def make_db(directory: str, mode: str = 'printport') -> str:
    src = f'sqlite+aiosqlite:///{Path(directory) / "src.db"}'
    dst = f'sqlite+aiosqlite:///{Path(directory) / "dst.db"}'
    e = create_async_engine(src)
    async with e.begin() as c:
        await c.run_sync(upstream_only)
        for s in SEED:
            await c.execute(text(s))
    await e.dispose()
    await migrate.copy(src, dst)
    e = create_async_engine(dst)
    async with e.begin() as c:
        await c.run_sync(lambda conn: eng.set_authority_sync(conn, mode, 'test cutover'))
    await e.dispose()
    return dst


def reg(**over):
    body = {'request_id': 'req-' + uuid.uuid4().hex, 'quantity': 2,
            'filament': {'vendor': 'Test Vendor', 'name': 'Matte PLA - Teal', 'material': 'PLA',
                         'color_hex': '#1aa5a0', 'weight': 1000, 'spool_weight': 150},
            'spool': {'location': 'Shelf A', 'lot_nr': 'L1', 'initial_weight': 1000}}
    body.update(over)
    return body


class CutoverTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.dst = asyncio.run(make_db(self.dir.name))
        self.env = patch.dict(os.environ, {**ENV, 'PRINT_INVENTORY_DB_URL': self.dst,
                                           'PRINT_DB_PATH': str(Path(self.dir.name) / 'app.sqlite3')})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def session(self, sub='alice'):
        return patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                     new_callable=AsyncMock, return_value={'sub': sub, 'groups': ['admins']})

    def events(self):
        async def q():
            e = create_async_engine(self.dst)
            async with e.connect() as c:
                rows = (await c.execute(text('SELECT event_uid, kind, source, state, weight_g, actor FROM pp_usage_event '
                                             'ORDER BY id'))).mappings().all()
            await e.dispose()
            return [dict(r) for r in rows]
        return asyncio.run(q())

    def test_ui_register_edit_archive_conflict_and_restart(self):
        with self.session(), TestClient(app) as c:
            st = c.get('/api/inventory/status').json()
            self.assertEqual((st['backend'], st['record'], st['writes_enabled']), ('native', 'printport', True))
            self.assertEqual([s['id'] for s in c.get('/api/inventory').json()['spools']], [1001])
            self.assertEqual(c.post('/api/inventory/register', json=reg()).status_code, 403)   # CSRF
            store = app.state.store
            ai = store.insert('ai_results', {'kind': 'photo', 'input_hash': 'h', 'provider': 'P', 'model': 'm', 'status': 'proposed',
                                             'result': {'proposal': {'manufacturer': 'Example', 'name': 'PLA'}, 'meta': {}}, 'sources': []})
            self.assertEqual(c.post('/api/inventory/register', json={**reg(), 'ai_result_id': '../x'}, headers=WRITE).status_code, 400)
            body = reg()
            out = c.post('/api/inventory/register', json={**body, 'ai_result_id': ai['id']}, headers=WRITE)
            self.assertEqual(out.status_code, 201, out.text)
            ids = out.json()['spool_ids']
            linked = store.get('ai_results', ai['id'])
            self.assertEqual((linked['status'], linked['result']['registration']['spool_ids']), ('accepted', ids))
            hist = c.get('/api/ai/activity?category=identification').json()['items']
            self.assertEqual((hist[0]['state'], hist[0]['registration']['basis'], hist[0]['registration']['existing_spool_ids']),
                             ('registered', 'recorded', ids))
            regs = c.get('/api/ai/activity?category=registration').json()['items']
            self.assertEqual((regs[0]['spool_ids'], regs[0]['ai_result_id']), (ids, ai['id']))
            self.assertEqual(c.get('/api/ai/activity?category=nope').status_code, 400)
            self.assertEqual(len(ids), 2)
            self.assertTrue(all(i > 1002 for i in ids), 'new IDs continue after the migrated ones')
            again = c.post('/api/inventory/register', json=body, headers=WRITE).json()
            self.assertEqual(again['spool_ids'], ids, 'a retried registration never duplicates')
            ok = c.patch(f'/api/inventory/spool/{ids[0]}', headers=WRITE,
                         json={'changes': {'location': 'Dry box 2'}, 'expected': {'location': 'Shelf A'}})
            self.assertEqual(ok.status_code, 200, ok.text)
            stale = c.patch(f'/api/inventory/spool/{ids[0]}', headers=WRITE,
                            json={'changes': {'location': 'Elsewhere'}, 'expected': {'location': 'Shelf A'}})
            self.assertEqual(stale.status_code, 409)
            weight = c.patch('/api/inventory/spool/1001', headers=WRITE,
                             json={'changes': {'remaining_weight': 500}, 'expected': {'remaining_weight': 587.75}})
            self.assertEqual(weight.status_code, 200, weight.text)
            arch = c.patch(f'/api/inventory/spool/{ids[1]}', headers=WRITE,
                           json={'changes': {'archived': True}, 'expected': {'archived': False}})
            self.assertEqual(arch.status_code, 200, arch.text)
        ev = self.events()
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]['kind'], ev[0]['source'], ev[0]['state'], ev[0]['actor']),
                         ('correction', 'person', 'applied', 'alice'))
        self.assertAlmostEqual(ev[0]['weight_g'], 87.75)
        with self.session(), TestClient(app) as c:   # restart: everything persisted
            self.assertEqual(c.get(f'/api/v1/spool/{ids[0]}').json()['location'], 'Dry box 2')
            self.assertTrue(c.get(f'/api/v1/spool/{ids[1]}').json()['archived'])
            self.assertAlmostEqual(c.get('/api/v1/spool/1001').json()['used_weight'], 500.0)

    def test_the_spool_editor_saves_initial_and_remaining_weight_together(self):
        """The editor's own request path (/api/inventory/spool/{id} with expected values), not /api/v1 directly."""
        with self.session(), TestClient(app) as c:
            before = c.get('/api/v1/spool/1001').json()
            r = c.patch('/api/inventory/spool/1001', headers=WRITE, json={
                'changes': {'initial_weight': 1200, 'remaining_weight': 900},
                'expected': {'initial_weight': before.get('initial_weight'), 'remaining_weight': before.get('remaining_weight')}})
            self.assertEqual(r.status_code, 200, r.text)
            after = c.get('/api/v1/spool/1001').json()
            self.assertEqual((after['initial_weight'], after['remaining_weight'], after['used_weight']), (1200, 900, 300))

    def test_rejected_mixed_patch_changes_nothing(self):
        with self.session(), TestClient(app) as c:
            before = c.get('/api/v1/spool/1001').json()
            r = c.patch('/api/v1/spool/1001', json={'used_weight': 10, 'filament_id': 999999999}, headers=WRITE)
            self.assertGreaterEqual(r.status_code, 400, r.text)
            after = c.get('/api/v1/spool/1001').json()
            self.assertEqual((after['used_weight'], after['filament']['id']), (before['used_weight'], before['filament']['id']))
            ok = c.patch('/api/v1/spool/1001', json={'used_weight': 10, 'location': 'Shelf Z'}, headers=WRITE)
            self.assertEqual(ok.status_code, 200, ok.text)
            self.assertEqual((ok.json()['used_weight'], ok.json()['location']), (10, 'Shelf Z'))
        self.assertEqual(len(self.events()), 1, 'one correction, recorded once')

    def test_consumption_paths(self):
        with self.session(), TestClient(app) as c:
            r = c.put('/api/v1/spool/1001/use', json={'use_weight': 10}, headers={**WRITE, 'Idempotency-Key': 'k-000001'})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertAlmostEqual(r.json()['used_weight'], 422.25)
            r = c.put('/api/v1/spool/1001/use', json={'use_weight': 10}, headers={**WRITE, 'Idempotency-Key': 'k-000001'})
            self.assertAlmostEqual(r.json()['used_weight'], 422.25, msg='same key never deducts twice')
            r = c.put('/api/v1/spool/1001/measure', json={'weight': 693}, headers=WRITE)   # 1000+193-693 = 500 used
            self.assertAlmostEqual(r.json()['used_weight'], 500.0)
            auto = c.post('/api/tokens', json={'name': 'moonraker', 'scopes': ['inventory:read', 'inventory:write']},
                          headers=WRITE).json()['token']
            manual = c.post('/api/tokens', json={'name': 'scale', 'scopes': ['inventory:read', 'inventory:write',
                                                                              'usage:manual']}, headers=WRITE).json()['token']
        with TestClient(app) as c:
            ha, hm = {'Authorization': 'Bearer ' + auto}, {'Authorization': 'Bearer ' + manual}
            r = c.put('/api/v1/spool/1001/use', json={'use_length': 1000}, headers=ha)
            self.assertEqual(r.status_code, 202, r.text)
            self.assertEqual(r.json()['state'], 'proposed')
            self.assertAlmostEqual(c.get('/api/v1/spool/1001', headers=ha).json()['used_weight'], 500.0,
                                   msg='automated deductions are never applied')
            # every spelling of the ID the router accepts takes the same guarded path
            for alias in ('%2B1001', '0001001', '1_001', '1001.0'):
                r = c.put(f'/api/v1/spool/{alias}/use', json={'use_weight': 7}, headers=ha)
                self.assertEqual(r.status_code, 202, (alias, r.text))
                self.assertEqual(c.patch(f'/api/v1/spool/{alias}', json={'used_weight': 1}, headers=ha).status_code, 403, alias)
            self.assertAlmostEqual(c.get('/api/v1/spool/1001', headers=ha).json()['used_weight'], 500.0)
            self.assertEqual(c.put('/api/v1/spool/1234567890/use', json={'use_weight': 7}, headers=ha).status_code, 404)
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'remaining_weight': 1}, headers=ha).status_code, 403)
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'remaining_weight': 1}, headers=hm).status_code, 200)
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'location': 'Shelf'}, headers=ha).status_code, 200)
            r = c.put('/api/v1/spool/1001/use', json={'use_weight': 5}, headers=hm)
            self.assertEqual(r.status_code, 200)
            self.assertAlmostEqual(r.json()['used_weight'], 1004.0)   # Spoolman semantics: floor at 0, no upper cap
            self.assertEqual(c.post('/api/printport/v1/usage/x/apply', headers=hm).status_code, 401)   # no scope
        ev = self.events()
        kinds = [(e['kind'], e['source'], e['state']) for e in ev]
        self.assertEqual(kinds, [('manual', 'person', 'applied'), ('correction', 'person', 'applied'),
                                 ('print', 'printer', 'proposed')] + [('print', 'printer', 'proposed')] * 4 +
                                [('correction', 'api-manual', 'applied'),
                                 ('manual', 'api-manual', 'applied')])

    def test_deletion_restrictions(self):
        with self.session(), TestClient(app) as c:
            tok = c.post('/api/tokens', json={'name': 'w', 'scopes': ['inventory:read', 'inventory:write']},
                         headers=WRITE).json()['token']
            self.assertEqual(c.delete('/api/v1/spool/1001', headers=WRITE).status_code, 403)   # not archived
            c.put('/api/v1/spool/1001/use', json={'use_weight': 1}, headers=WRITE)
            c.patch('/api/v1/spool/1001', json={'archived': True}, headers=WRITE)
            self.assertEqual(c.delete('/api/v1/spool/1001', headers=WRITE).status_code, 403)   # has usage history
            self.assertEqual(c.delete('/api/v1/filament/42', headers=WRITE).status_code // 100, 4)  # still referenced
            self.assertIn(c.delete('/api/v1/spool/1002', headers=WRITE).status_code, (200, 204))  # archived, no history
        with TestClient(app) as c:
            self.assertEqual(c.delete('/api/v1/vendor/7', headers={'Authorization': 'Bearer ' + tok}).status_code, 403)

    def test_rollback_retired_refuses_writes(self):
        async def retire():
            e = create_async_engine(self.dst)
            async with e.begin() as c:
                await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'retired', 'rollback'))
            await e.dispose()
        asyncio.run(retire())
        with self.session(), TestClient(app) as c:
            self.assertEqual(c.get('/api/inventory/status').json()['backend'], 'spoolman')
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'location': 'x'}, headers=WRITE).status_code, 423)
            self.assertEqual(c.put('/api/v1/spool/1001/use', json={'use_weight': 1}, headers=WRITE).status_code, 423)
            self.assertEqual(c.post('/api/inventory/register', json=reg(), headers=WRITE).status_code, 403)

    def test_legacy_address(self):
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=legacy.build(app)),
                                         base_url='http://192.0.2.1:7912') as c:
                r = await c.get('/spool/show/17')
                self.assertEqual((r.status_code, r.headers['location']), (302, ORIGIN + '/#/inventory/spool/17'))
                self.assertEqual((await c.get('/')).headers['location'], ORIGIN + '/')
                self.assertEqual((await c.get('/api/v1/spool')).status_code, 401)
                self.assertEqual((await c.post('/spool/show/17')).status_code, 405)
        asyncio.run(go())


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_use_and_edits(self):
        with tempfile.TemporaryDirectory() as d:
            dst = await make_db(d)
            n = Native()
            await n.start(dst)
            current_user.set({'sub': 'alice'})
            async with n.client() as c:
                same = await asyncio.gather(*[c.put('/api/v1/spool/1001/use', json={'use_weight': 2},
                                                    headers={'Idempotency-Key': 'same-key-1'}) for _ in range(8)])
                diff = await asyncio.gather(*[c.put('/api/v1/spool/1001/use', json={'use_weight': 1},
                                                    headers={'Idempotency-Key': f'diff-key-{i}'}) for i in range(8)])
                self.assertTrue(all(r.status_code == 200 for r in same + diff), [r.text for r in same + diff][:2])
                final = (await c.get('/api/v1/spool/1001')).json()['used_weight']
            self.assertAlmostEqual(final, 412.25 + 2 + 8)
            async with n.engine.connect() as conn:
                self.assertEqual((await conn.execute(text("SELECT COUNT(*) FROM pp_usage_event WHERE state='applied'")))
                                 .scalar_one(), 9)
            await n.stop()


if __name__ == '__main__':
    unittest.main()
