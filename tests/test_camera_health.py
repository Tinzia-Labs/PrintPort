"""Camera relay monitor: down after consecutive failures, recovery, readiness unaffected."""
import asyncio
import unittest

import httpx

from services.printport.camera_health import CameraRelayMonitor


class CameraRelayMonitorTests(unittest.TestCase):
    def run_probe_sequence(self, answers):
        state = {'i': 0}

        def handler(req: httpx.Request):
            assert str(req.url) == 'http://camera:1984/api'
            a = answers[min(state['i'], len(answers) - 1)]
            state['i'] += 1
            if a == 'refused':
                raise httpx.ConnectError('refused', request=req)
            return httpx.Response(a)

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                m = CameraRelayMonitor(lambda: 'http://camera:1984', c)
                return m, [await m.probe() for _ in answers]
        return asyncio.run(go())

    def test_single_miss_is_not_an_outage_then_down_then_recovered(self):
        with self.assertLogs('printport.camera', level='WARNING') as logs:
            m, seq = self.run_probe_sequence([200, 'refused', 'refused', 'refused', 200])
        self.assertEqual(seq, ['ok', 'ok', 'down', 'down', 'ok'])
        self.assertEqual(m.failures, 0)
        text = '\n'.join(logs.output)
        self.assertEqual(text.count('unreachable'), 1)              # logged once, not every probe
        self.assertIn('docker restart', text)
        self.assertIn('recovered', text)

    def test_http_error_counts_as_failure_and_off_when_unconfigured(self):
        _, seq = self.run_probe_sequence([503, 503])
        self.assertEqual(seq, ['unknown', 'down'])

        async def off():
            async with httpx.AsyncClient() as c:
                m = CameraRelayMonitor(lambda: None, c)
                m.start()                                           # no task without a relay
                return m.status, await m.probe(), m._task
        self.assertEqual(asyncio.run(off()), ('off', 'off', None))


if __name__ == '__main__':
    unittest.main()
