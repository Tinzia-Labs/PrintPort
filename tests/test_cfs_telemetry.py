import unittest
import httpx
from services.printport_cfs.moonraker import MoonrakerClient
from services.printport_cfs.telemetry import temperatures, cfs_environment


class TelemetryTests(unittest.IsolatedAsyncioTestCase):
    def test_unknown_nonfinite_and_targets_are_not_invented(self):
        data = temperatures({'extruder': {'temperature': 203.25, 'target': 210},
                             'heater_bed': {'temperature': float('nan')},
                             'temperature_sensor chamber_temp': {'temperature': 30.5}})
        self.assertEqual(data['nozzle'], {'actual': 203.2, 'target': 210.0})
        self.assertEqual(data['bed']['actual'], None)
        self.assertEqual(data['chamber'], {'actual': 30.5, 'target': None})
        self.assertEqual(cfs_environment({'T1': {'state': 'connect', 'temperature': '21',
                                                    'dry_and_humidity': '41'}}),
                         {'temperature_c': 21.0, 'humidity_percent': 41.0, 'unit': 'T1'})   # verified on K2 CFS fw 1.5.3
        self.assertEqual(cfs_environment({'T1': {'state': 'connect', 'temperature': 'None', 'dry_and_humidity': 'nan'}}),
                         {'temperature_c': None, 'humidity_percent': None})

    async def test_optional_sensor_discovery_and_failure_are_nonfatal(self):
        calls = []
        def handler(request):
            calls.append((request.url.path, dict(request.url.params)))
            if request.url.path == '/printer/info':
                return httpx.Response(200, json={'result': {'state': 'ready'}})
            if request.url.path == '/printer/objects/list':
                return httpx.Response(200, json={'result': {'objects': ['extruder', 'heater_bed']}})
            if 'extruder' in request.url.params:
                return httpx.Response(200, json={'result': {'status': {
                    'extruder': {'temperature': 220, 'target': 230},
                    'heater_bed': {'temperature': 60, 'target': 65}}}})
            return httpx.Response(200, json={'result': {'status': {'filament_rack': {}, 'box': {}}}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await MoonrakerClient('http://printer.invalid', client).observation()
        self.assertEqual(result['temperatures']['nozzle']['actual'], 220)
        self.assertIsNone(result['temperatures']['chamber']['actual'])
        self.assertEqual(calls[-1][1], {'extruder': '', 'heater_bed': ''})
