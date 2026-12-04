"""Spoolman registration/editing integrity tests.

Unit validation runs everywhere. Integration tests run against a disposable
Spoolman (never production) when PRINTPORT_TEST_SPOOLMAN_URL is set, e.g.
  docker run -d -p 127.0.0.1:18301:8000 -e SPOOLMAN_PORT=8000 ghcr.io/donkie/spoolman:0.27.1
  PRINTPORT_TEST_SPOOLMAN_URL=http://127.0.0.1:18301 python -m unittest tests.test_spoolman_writer
"""
import asyncio
import os
import tempfile
import unittest
import uuid
from pathlib import Path

import httpx

from services.printport.spoolman_writer import (SpoolmanWriteError, SpoolmanWriter, Uncertain,
                                                    validate_registration)
from services.printport.store import Store

URL = os.environ.get('PRINTPORT_TEST_SPOOLMAN_URL')
PRODUCTION_HOSTS = ('192.168.20.50', 'printport.example.com')


def rid():
    return str(uuid.uuid4())


def reg(**over):
    body = {'request_id': rid(), 'quantity': 2,
            'filament': {'vendor': 'Test Vendor ' + uuid.uuid4().hex[:6], 'name': 'Matte PLA - Teal', 'material': 'PLA',
                         'color_hex': '#1aa5a0', 'weight': 1000, 'spool_weight': 150},
            'spool': {'location': 'Shelf A', 'lot_nr': 'L1', 'initial_weight': 1000}, 'barcode': '6970000000011'}
    body.update(over)
    return body


class ValidationTests(unittest.TestCase):
    def test_rejects_bad_input(self):
        bad = [None, {}, reg(request_id='short'), reg(quantity=0), reg(quantity=21), reg(quantity=True),
               reg(filament={'vendor': 'X', 'name': 'Y'}),
               reg(filament={'vendor': 'X', 'name': 'Y', 'material': 'PLA', 'color_hex': 'zzzzzz'}),
               reg(filament={'vendor': 'X', 'name': 'Y', 'material': 'PLA', 'diameter': float('nan')}),
               reg(filament={'vendor': 'X', 'name': 'Y', 'material': 'PLA', 'evil': 1}),
               reg(filament={'existing_id': 3, 'name': 'extra'}),
               reg(spool={'remaining_weight': 5}), reg(spool={'location': 'x' * 65}),
               reg(barcode='bad code with spaces')]
        for body in bad:
            with self.assertRaises(SpoolmanWriteError, msg=repr(body)[:120]):
                validate_registration(body)

    def test_normalizes(self):
        out = validate_registration(reg())
        self.assertEqual(out['filament']['color_hex'], '1AA5A0')
        self.assertEqual(out['filament']['diameter'], 1.75)


class FaultTransport(httpx.AsyncBaseTransport):
    """Forwards to Spoolman; can drop responses or refuse connections on demand."""

    def __init__(self):
        self.inner = httpx.AsyncHTTPTransport()
        self.drop_after_send = 0   # number of upcoming spool POSTs whose response is lost
        self.refuse = 0            # number of upcoming spool POSTs refused before sending
        self.posts = 0
        self.created: list[int] = []   # ids of spools Spoolman created, also when the answer was lost

    async def handle_async_request(self, request):
        is_spool_post = request.method == 'POST' and request.url.path.endswith('/api/v1/spool')
        if is_spool_post and self.refuse:
            self.refuse -= 1
            raise httpx.ConnectError('refused', request=request)
        response = await self.inner.handle_async_request(request)
        if is_spool_post:
            self.posts += 1
            await response.aread()
            if response.status_code < 300:
                self.created.append(response.json()['id'])
            if self.drop_after_send:
                self.drop_after_send -= 1
                await response.aread()
                raise httpx.ReadTimeout('lost response', request=request)
        return response


class MalformedReplyTests(unittest.IsolatedAsyncioTestCase):
    """A 200 reply of the wrong shape is a 502 SpoolmanWriteError, never a TypeError past the error handling."""

    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / 'p.sqlite3')
        self.replies = {}

        def answer(request):
            return httpx.Response(200, json=self.replies.get(request.url.path, []))
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        self.writer = SpoolmanWriter('http://inventory.invalid', self.client, self.store)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.store.close()
        self.dir.cleanup()

    async def test_wrong_shapes_are_refused_as_malformed(self):
        for path, reply in (('/api/v1/filament/7', None), ('/api/v1/filament/7', []), ('/api/v1/filament/7', {'id': '7'}),
                            ('/api/v1/vendor', None), ('/api/v1/vendor', {'id': 1}), ('/api/v1/vendor', [1, 2])):
            self.replies = {path: reply}
            target = path.removeprefix('/api/v1')
            with self.assertRaises(SpoolmanWriteError, msg=(path, reply)) as caught:
                await self.writer._get(target)
            self.assertEqual(caught.exception.status, 502)
        self.replies = {'/api/v1/filament/7': None}
        with self.assertRaises(SpoolmanWriteError):
            await self.writer.resolve_filament({'existing_id': 7}, 'a')
        # a matching vendor without its id is malformed, never a KeyError past the error handling
        self.replies = {'/api/v1/vendor': [{'name': 'Acme'}]}
        with self.assertRaises(SpoolmanWriteError) as caught:
            await self.writer.resolve_vendor('Acme')
        self.assertEqual(caught.exception.status, 502)
        for malformed in ([{'id': 7, 'vendor': 'bad'}], [{'id': 7, 'filament': {'id': 1, 'vendor': 3}}]):
            self.replies = {'/api/v1/filament': malformed}
            with self.assertRaises(SpoolmanWriteError) as caught:
                await self.writer._get('/filament')
            self.assertEqual(caught.exception.status, 502)
        self.replies = {'/api/v1/filament': [{'id': 7, 'vendor': None}, {'id': 8, 'vendor': {'id': 1, 'name': 'V'}}]}
        self.assertEqual(len(await self.writer._get('/filament')), 2)
        self.replies = {'/api/v1/field/spool': [{'key': 'rank', 'name': 'Rank'}]}
        self.assertEqual(await self.writer._get('/field/spool'), [{'key': 'rank', 'name': 'Rank'}])

    async def test_well_formed_replies_pass(self):
        self.replies = {'/api/v1/filament/7': {'id': 7}, '/api/v1/vendor': [{'id': 1, 'name': 'V'}]}
        self.assertEqual(await self.writer._get('/filament/7'), {'id': 7})
        self.assertEqual(await self.writer._get('/vendor'), [{'id': 1, 'name': 'V'}])


@unittest.skipUnless(URL, 'set PRINTPORT_TEST_SPOOLMAN_URL to a disposable Spoolman')
class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        assert not any(h in URL for h in PRODUCTION_HOSTS), 'refusing to run write tests against production'
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / 'p.sqlite3')
        self.transport = FaultTransport()
        self.client = httpx.AsyncClient(transport=self.transport, timeout=10)
        self.writer = SpoolmanWriter(URL, self.client, self.store)

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.transport.inner.aclose()
        self.store.close()
        self.dir.cleanup()

    async def spools_of(self, filament_id):
        return await self.writer._get(f'/spool?filament.id={filament_id}')

    async def test_register_creates_vendor_filament_and_spools(self):
        body = reg()
        out = await self.writer.register(body, 'alice')
        self.assertEqual(out['status'], 'complete')
        self.assertEqual(len(out['spool_ids']), 2)
        spools = await self.spools_of(out['filament_id'])
        self.assertEqual(sorted(s['id'] for s in spools), sorted(out['spool_ids']))
        self.assertTrue(all(s['location'] == 'Shelf A' and s['lot_nr'] == 'L1' for s in spools))
        self.assertTrue(all(s['used_weight'] == 0 for s in spools), 'no deductions')
        self.assertEqual(self.store.barcode_lookup('6970000000011')['spoolman_filament_id'], out['filament_id'])

    async def test_replay_is_idempotent(self):
        body = reg()
        first = await self.writer.register(body, 'alice')
        again = await self.writer.register(body, 'alice')
        self.assertTrue(again['replayed'])
        self.assertEqual(first['spool_ids'], again['spool_ids'])
        self.assertEqual(len(await self.spools_of(first['filament_id'])), 2)

    async def test_request_id_reuse_with_different_payload_is_refused(self):
        body = reg()
        await self.writer.register(body, 'alice')
        with self.assertRaises(SpoolmanWriteError) as ctx:
            await self.writer.register({**body, 'quantity': 3}, 'alice')
        self.assertEqual(ctx.exception.status, 409)

    async def test_existing_filament_is_reused_not_duplicated(self):
        body = reg(quantity=1)
        first = await self.writer.register(body, 'alice')
        second = await self.writer.register({**body, 'request_id': rid()}, 'alice')
        self.assertEqual(first['filament_id'], second['filament_id'])
        third = await self.writer.register(reg(quantity=1, filament={'existing_id': first['filament_id']}), 'alice')
        self.assertEqual(third['filament_id'], first['filament_id'])
        self.assertEqual(len(await self.spools_of(first['filament_id'])), 3)

    async def test_lost_response_is_adopted_on_retry_without_duplicates(self):
        body = reg(quantity=3)
        self.transport.drop_after_send = 1
        with self.assertRaises(Uncertain):
            await self.writer.register(body, 'alice')
        journal = self.store.one('SELECT * FROM registrations WHERE request_id=?', (body['request_id'],))
        self.assertEqual(journal['status'], 'uncertain')
        out = await self.writer.register(body, 'alice')
        self.assertEqual(out['status'], 'complete')
        spools = await self.spools_of(out['filament_id'])
        self.assertEqual(len(spools), 3, 'exactly the requested quantity exists')
        self.assertEqual(sorted(s['id'] for s in spools), sorted(out['spool_ids']))

    async def test_refused_connection_resumes_partial_registration(self):
        body = reg(quantity=3)
        self.transport.refuse = 0
        # Let one spool through, then refuse the next.
        original = self.transport.handle_async_request
        count = {'n': 0}

        async def flaky(request):
            if request.method == 'POST' and request.url.path.endswith('/api/v1/spool'):
                count['n'] += 1
                if count['n'] == 2:
                    raise httpx.ConnectError('down', request=request)
            return await original(request)
        self.transport.handle_async_request = flaky
        with self.assertRaises(SpoolmanWriteError) as ctx:
            await self.writer.register(body, 'alice')
        self.assertEqual(ctx.exception.status, 503)
        journal = self.store.one('SELECT * FROM registrations WHERE request_id=?', (body['request_id'],))
        self.assertEqual(len(journal['spoolman_spool_ids']), 1)
        self.transport.handle_async_request = original
        out = await self.writer.register(body, 'alice')
        self.assertEqual(len(out['spool_ids']), 3)
        self.assertEqual(len(await self.spools_of(out['filament_id'])), 3)

    async def test_concurrent_duplicate_submissions_create_once(self):
        body = reg(quantity=2)
        results = await asyncio.gather(self.writer.register(body, 'a'), self.writer.register(body, 'b'))
        self.assertEqual(results[0]['spool_ids'], results[1]['spool_ids'])
        self.assertEqual(len(await self.spools_of(results[0]['filament_id'])), 2)

    async def test_adoption_ignores_spools_claimed_by_other_registrations(self):
        base = reg(quantity=1)
        other = await self.writer.register(base, 'alice')
        body = {**base, 'request_id': rid(), 'quantity': 2}
        self.transport.drop_after_send = 1
        with self.assertRaises(Uncertain):
            await self.writer.register(body, 'alice')
        out = await self.writer.register(body, 'alice')
        self.assertNotIn(other['spool_ids'][0], out['spool_ids'])
        self.assertEqual(len(await self.spools_of(out['filament_id'])), 3)

    async def test_another_registrations_lost_spool_is_never_adopted(self):
        a = reg(quantity=1)
        self.transport.drop_after_send = 1
        with self.assertRaises(Uncertain):
            await self.writer.register(a, 'alice')                    # A created a spool, the answer was lost
        a_id = set(self.transport.created)
        b = {**a, 'request_id': rid()}
        self.transport.drop_after_send = 1
        with self.assertRaises(Uncertain):
            await self.writer.register(b, 'bob')                      # B too
        b_id = set(self.transport.created) - a_id
        out_b = await self.writer.register(b, 'bob')
        out_a = await self.writer.register(a, 'alice')
        self.assertEqual((len(a_id), len(b_id)), (1, 1))
        self.assertEqual((set(out_a['spool_ids']), set(out_b['spool_ids'])), (a_id, b_id), 'each recovers its own spool')
        self.assertEqual(len(await self.spools_of(out_a['filament_id'])), 2, 'each adopted only its own spool')

    async def test_unreadable_success_is_uncertain(self):
        body = reg(quantity=1)
        inner = self.transport.handle_async_request

        async def garbled(request):
            r = await inner(request)
            if request.method == 'POST' and request.url.path.endswith('/api/v1/spool'):
                await r.aread()
                return httpx.Response(201, content=b'<html>', headers={'content-type': 'text/html'})
            return r
        self.transport.handle_async_request = garbled
        with self.assertRaises(Uncertain):
            await self.writer.register(body, 'alice')
        self.transport.handle_async_request = inner
        out = await self.writer.register(body, 'alice')
        self.assertEqual(len(await self.spools_of(out['filament_id'])), 1)

    async def test_edit_with_optimistic_concurrency(self):
        out = await self.writer.register(reg(quantity=1), 'alice')
        sid = out['spool_ids'][0]
        updated = await self.writer.edit('spool', sid, {'changes': {'location': 'Dry box', 'remaining_weight': 640},
                                                        'expected': {'location': 'Shelf A', 'remaining_weight': 1000}}, 'alice')
        self.assertEqual(updated['location'], 'Dry box')
        self.assertAlmostEqual(updated['remaining_weight'], 640)
        with self.assertRaises(SpoolmanWriteError) as ctx:
            await self.writer.edit('spool', sid, {'changes': {'location': 'Other'}, 'expected': {'location': 'Shelf A'}}, 'bob')
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual((await self.writer._get(f'/spool/{sid}'))['location'], 'Dry box')
        with self.assertRaises(SpoolmanWriteError):
            await self.writer.edit('spool', sid, {'changes': {'location': 'X'}, 'expected': {}}, 'bob')
        with self.assertRaises(SpoolmanWriteError):
            await self.writer.edit('spool', sid, {'changes': {'used_weight': 1}, 'expected': {'used_weight': 0}}, 'bob')
        archived = await self.writer.edit('spool', sid, {'changes': {'archived': True}, 'expected': {'archived': False}}, 'alice')
        self.assertTrue(archived['archived'])
        audit = self.store.query("SELECT action FROM audit WHERE action LIKE 'spoolman.spool.edit'")
        self.assertEqual(len(audit), 2)

    async def test_filament_edit(self):
        out = await self.writer.register(reg(quantity=1), 'alice')
        fid = out['filament_id']
        row = await self.writer.edit('filament', fid, {'changes': {'settings_extruder_temp': 215, 'color_hex': '#00FF00'},
                                                       'expected': {'settings_extruder_temp': None, 'color_hex': '1AA5A0'}}, 'alice')
        self.assertEqual(row['settings_extruder_temp'], 215)
        self.assertEqual(row['color_hex'].upper(), '00FF00')

    async def test_missing_items(self):
        with self.assertRaises(SpoolmanWriteError) as ctx:
            await self.writer.edit('spool', 999999, {'changes': {'location': 'x'}, 'expected': {'location': None}}, 'a')
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(SpoolmanWriteError):
            await self.writer.register(reg(filament={'existing_id': 999999}), 'a')


if __name__ == '__main__':
    unittest.main()
