import unittest
import httpx
from services.printport.spoolman import InventoryUnavailable, SpoolmanReader


class SpoolmanReaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_reads_supported_api_and_normalizes_unknowns(self):
        requests = []
        def handler(request):
            requests.append((request.method, request.url.path))
            return httpx.Response(200, json=[{'id': 41, 'remaining_weight': 350,
                'filament': {'name': 'PLA', 'material': 'PLA', 'vendor': {'name': 'Example'}}}])
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reader = SpoolmanReader('http://fixture.invalid:8000', client)
            spool = (await reader.list_spools())[0]
        self.assertEqual(requests, [('GET', '/api/v1/spool')])
        self.assertEqual(spool['remaining_weight'], 350)
        self.assertEqual(spool['filament']['manufacturer'], 'Example')
        self.assertIsNone(spool['filament']['color'])
        self.assertIsNone(spool['archived'])
        from services.printport.spoolman import normalize_spool
        self.assertIsNone(normalize_spool({'archived': 'false'})['archived'])
        self.assertFalse(normalize_spool({'archived': False})['archived'])

    async def test_rejects_bad_shape_redirects_and_credentials(self):
        for response in (httpx.Response(200, json={'not':'a list'}),
                         httpx.Response(302, headers={'location':'http://elsewhere/'}),
                         httpx.Response(503)):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
                with self.assertRaises(InventoryUnavailable):
                    await SpoolmanReader('http://fixture.invalid', client).list_spools()
                with self.assertRaises(ValueError):
                    SpoolmanReader('http://user:password@fixture.invalid', client)
