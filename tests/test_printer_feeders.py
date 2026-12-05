"""Feeder normalisation and adapter transports against fixture payloads (no physical printers)."""
import asyncio
import json
import struct
import unittest
from pathlib import Path

import httpx

from services.printport_printers import adapters, bambu, discovery, feeders

FIX = Path(__file__).parent / 'fixtures' / 'printers'
load = lambda n: json.loads((FIX / n).read_text())  # noqa: E731
BOX = json.loads((Path(__file__).parent / 'fixtures' / 'creality_k2_status.json').read_text())


class FeederTests(unittest.TestCase):
    def test_bambu_ams_units_ht_and_external(self):
        units = feeders.bambu_units(load('bambu_x1c_pushall.json')['print'])
        self.assertEqual([u['name'] for u in units], ['AMS A', 'AMS B', 'AMS HT 1', 'External spool'])
        a = units[0]['slots']
        self.assertEqual([s['label'] for s in a], ['A1', 'A2', 'A3', 'A4'])
        self.assertEqual((a[0]['state'], a[0]['color'], a[0]['remaining_pct'], a[0]['tag_reported']), ('loaded', '#ffffff', 87, True))
        self.assertEqual((a[2]['state'], a[2]['remaining_pct']), ('empty', None))
        self.assertEqual((a[3]['remaining_pct'], a[3]['tag_reported']), (None, False))  # -1 = unknown (no tag)
        self.assertEqual([s['state'] for s in units[1]['slots']], ['loaded', 'empty', 'empty', 'empty'])
        self.assertEqual((units[2]['kind'], units[2]['slots'][0]['label']), ('bambu-ams-ht', 'HT1'))
        self.assertEqual((units[3]['slots'][0]['label'], units[3]['slots'][0]['material']), ('Ext', 'TPU'))
        obs = bambu.normalize(load('bambu_x1c_pushall.json')['print'], 'SERIAL01')
        self.assertEqual((obs['printer']['print_status'], obs['printer']['progress'], obs['temperatures']['nozzle']['target']),
                         ('printing', 0.42, 220))

    def test_happy_hare_units_split(self):
        st = load('klipper_happy_hare.json')
        units = feeders.happy_hare_units(st['mmu'], st['mmu_machine'])
        self.assertEqual([(u['name'], len(u['slots'])) for u in units], [('ERCF', 4), ('Tradrack', 4)])
        g = units[0]['slots'] + units[1]['slots']
        self.assertEqual([s['state'] for s in g], ['loaded', 'loaded', 'loaded', 'empty', 'unknown', 'loaded', 'empty', 'loaded'])
        self.assertEqual([s['color'] for s in g][:3] + [g[5]['color'], g[7]['color']], ['#ff0000', '#00ff00', '#0000ff', None, '#123456'])
        self.assertEqual(len(feeders.happy_hare_units(st['mmu'])), 1)

    def test_afc_lanes_by_unit(self):
        units = feeders.afc_units(load('klipper_afc.json'))
        self.assertEqual([(u['name'], [s['label'] for s in u['slots']]) for u in units],
                         [('Turtle_1', ['lane1', 'lane2', 'lane3', 'lane4']), ('Turtle_2', ['lane5'])])
        s = units[0]['slots']
        self.assertEqual((s[0]['state'], s[0]['color'], s[0]['remaining_g'], s[2]['state']), ('loaded', '#ff8800', 812.5, 'empty'))

    def test_ace_slots(self):
        units = feeders.ace_units(load('klipper_ace.json'))
        self.assertEqual(len(units), 1)
        s = units[0]['slots']
        self.assertEqual([x['label'] for x in s], ['1', '2', '3', '4'])
        self.assertEqual((s[0]['color'], s[0]['tag_reported'], s[2]['state'], s[3]['tag_reported']), ('#ffffff', True, 'empty', True))

    def test_creality_multiple_cfs_keep_unit1_labels(self):
        box = json.loads(json.dumps(BOX))
        box['state'] = 'connect'
        box['T2'] = json.loads(json.dumps(box['T1']))
        units = feeders.creality_units(box, 'k2')
        self.assertEqual([u['name'] for u in units], ['CFS-1', 'CFS-2'])
        self.assertEqual([s['label'] for s in units[0]['slots']], ['1A', '1B', '1C', '1D', 'SP'])
        self.assertEqual([s['label'] for s in units[1]['slots']], ['2A', '2B', '2C', '2D'])

    def test_prusalink_and_declared_mmu(self):
        obs = adapters.prusalink_normalize(load('prusalink_status.json'),
                                           {'declared_feeders': [{'kind': 'prusa-mmu3', 'name': 'MMU3', 'slots': 5}]})
        self.assertEqual((obs['printer']['print_status'], obs['printer']['progress'], obs['temperatures']['bed']['actual']),
                         ('printing', 0.37, 59.9))
        self.assertEqual([s['label'] for s in obs['feeders'][0]['slots']], ['1', '2', '3', '4', '5'])
        self.assertFalse(obs['feeders'][0]['reported'])

    def test_support_levels_never_overstate(self):
        for a in adapters.REGISTRY.values():
            for gated in ('printer_writes', 'rfid_write', 'auto_deductions'):
                self.assertEqual(a.support[gated], 'unsupported', a.kind)
            self.assertTrue(set(a.support.values()) <= set(adapters.LEVELS))
            if a.status == 'planned':
                self.assertEqual(set(a.support.values()), {'unsupported'})
        validated = {k for a in adapters.REGISTRY.values() for k, v in a.support.items() if v == 'validated' and a.kind != 'creality-k2'}
        self.assertEqual(validated, set(), 'only the owner K2 + CFS has been physically validated')

    def test_moonraker_adapter_reads_feeders_and_sensors(self):
        objects = ['print_stats', 'extruder', 'heater_bed', 'mmu', 'mmu_machine', 'filament_switch_sensor runout',
                   'temperature_sensor mcu_temp']
        hh = load('klipper_happy_hare.json')
        seen = []

        def handler(req: httpx.Request):
            seen.append(req.method)
            if req.url.path == '/printer/objects/list':
                return httpx.Response(200, json={'result': {'objects': objects}})
            if req.url.path == '/printer/objects/query':
                return httpx.Response(200, json={'result': {'status': {**hh, 'print_stats': {'state': 'standby'},
                    'extruder': {'temperature': 25, 'target': 0}, 'filament_switch_sensor runout': {'filament_detected': True, 'enabled': True},
                    'temperature_sensor mcu_temp': {'temperature': 41.2}}}})
            if req.url.path == '/printer/info':
                return httpx.Response(200, json={'result': {'state': 'ready', 'hostname': 'voron'}})
            return httpx.Response(200, json={'result': {'jobs': []}})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                return await adapters.make_adapter('moonraker', 'http://192.0.2.9:7125', c, 'voron',
                                                   {'declared_feeders': [{'kind': 'external', 'name': 'Side holder', 'slots': 1, 'prefix': 'E'}]}).observe()
        obs = asyncio.run(run())
        self.assertEqual([u['name'] for u in obs['feeders']], ['ERCF', 'Tradrack', 'Side holder'])
        self.assertEqual(obs['feeders'][2]['slots'][0]['label'], 'E1')
        self.assertEqual({s['name']: s.get('filament_detected', s.get('temperature')) for s in obs['sensors']},
                         {'runout': True, 'mcu_temp': 41.2})
        self.assertEqual(set(seen), {'GET'})


class BambuMqttTests(unittest.TestCase):
    """The fake broker listens on loopback, which the printer address guard refuses in production;
    these tests allow exactly that address (netguard has its own tests)."""
    def setUp(self):
        from unittest.mock import patch as _patch
        from services.printport_printers import netguard

        async def resolve(host, port):
            if host == '127.0.0.1':
                return host
            return await real(host, port)
        real = netguard.resolve
        self._guard = _patch.object(netguard, 'resolve', resolve)
        self._guard.start()
        self.addCleanup(self._guard.stop)

    def test_pushall_over_fake_broker(self):
        report = load('bambu_x1c_pushall.json')
        received = []

        async def broker(reader, writer):
            head, body = await bambu.read_packet(reader)
            received.append(('connect', body))
            writer.write(bytes([0x20, 2, 0, 0]))
            for _ in range(2):
                head, body = await bambu.read_packet(reader)
                received.append((head >> 4, body))
            payload = json.dumps(report).encode()
            topic = b'device/SERIAL01/report'
            pub = struct.pack('!H', len(topic)) + topic + payload
            writer.write(bytes([0x30]) + bambu._remaining(len(pub)) + pub)
            await writer.drain()
            await asyncio.sleep(0.2)
            writer.close()

        async def run():
            server = await asyncio.start_server(broker, '127.0.0.1', 0)
            port = server.sockets[0].getsockname()[1]
            async with server:
                return await bambu.fetch_report('127.0.0.1', 'SERIAL01', 'code1234', timeout=3, port=port, tls=False)
        state = asyncio.run(run())
        self.assertEqual(state['gcode_state'], 'RUNNING')
        self.assertIn(b'bblp', received[0][1])
        kinds = [k for k, _ in received[1:]]
        self.assertEqual(kinds, [8, 3])  # SUBSCRIBE then the single PUBLISH
        _, publish = received[2]
        topic, payload = bambu.parse_publish(0x30, publish)
        self.assertEqual((topic, json.loads(payload)), ('device/SERIAL01/request', {'pushing': {'sequence_id': '0', 'command': 'pushall'}}))

    def test_rejected_access_code(self):
        async def broker(reader, writer):
            await bambu.read_packet(reader)
            writer.write(bytes([0x20, 2, 0, 5]))
            await writer.drain()
            writer.close()

        async def run():
            server = await asyncio.start_server(broker, '127.0.0.1', 0)
            async with server:
                await bambu.fetch_report('127.0.0.1', 'SERIAL01', 'bad', timeout=3, port=server.sockets[0].getsockname()[1], tls=False)
        with self.assertRaisesRegex(bambu.BambuError, 'access code'):
            asyncio.run(run())


class DiscoveryTests(unittest.TestCase):
    def test_subnet_rules(self):
        self.assertEqual(str(discovery.check_subnet('192.168.20.7/24')), '192.168.20.0/24')
        for bad in ('8.8.8.0/24', '192.168.0.0/16', '127.0.0.0/24', '172.16.48.0/24', 'nonsense', '169.254.1.0/24'):
            with self.assertRaises(ValueError, msg=bad):
                discovery.check_subnet(bad)

class DeclaredLabelTests(unittest.TestCase):
    def test_declared_labels_never_collide(self):
        from services.printport_printers.adapters import declared_units
        reported = [{'slots': [{'label': '1A'}, {'label': 'SP'}]}]
        units = declared_units({'declared_feeders': [{'kind': 'external', 'slots': 1}, {'kind': 'external', 'slots': 1},
                                                     {'kind': 'creality-cfs', 'slots': 4}, {'kind': 'prusa-mmu3', 'slots': 5}]},
                               taken=reported)
        labels = [s['label'] for u in units for s in u['slots']]
        self.assertEqual(labels[:3], ['Ext', 'Ext-2', '1A-2'])
        self.assertEqual(labels[-5:], ['1', '2', '3', '4', '5'])
        self.assertEqual(len(labels), len(set(labels)))
        self.assertTrue(all(u['reported'] is False for u in units))


if __name__ == '__main__':
    unittest.main()
