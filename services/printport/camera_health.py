"""Camera relay health.

The relay (go2rtc) is a separate container. Printport probes its local API, which does not open
the printer's camera, on a fixed interval. It logs state changes and reports the state in
/readyz and Settings. The camera is optional, so a failing relay never makes Printport unready.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

import httpx

log = logging.getLogger('printport.camera')

INTERVAL = 60.0
FAILURES_BEFORE_DOWN = 2       # one missed probe (e.g. during a relay restart) is not an outage
PROBE_DEADLINE = 6.0           # seconds for a whole probe (connect, request, status line)


class CameraRelayMonitor:
    def __init__(self, url: Callable[[], str | None], client: httpx.AsyncClient, interval: float = INTERVAL):
        self._url, self._client, self._interval = url, client, interval
        self._task: asyncio.Task | None = None
        self.failures = 0
        self.status = 'off' if url() is None else 'unknown'
        self.checked_at: float | None = None
        self.last_ok_at: float | None = None
        self.detail: str | None = None

    def snapshot(self) -> dict:
        return {'status': self.status, 'checked_at': self.checked_at, 'last_ok_at': self.last_ok_at,
                'consecutive_failures': self.failures, 'detail': self.detail}

    async def probe(self) -> str:
        base = self._url()
        if base is None:
            self.status, self.detail = 'off', None
            return self.status
        self.checked_at = time.time()
        async def status() -> int:
            # only the status line is needed: the body is never read, so a relay that keeps sending a body
            # cannot hold the probe open
            async with self._client.stream('GET', base + '/api', timeout=httpx.Timeout(4, connect=3),
                                           follow_redirects=False) as r:
                return r.status_code
        try:
            code = await asyncio.wait_for(status(), PROBE_DEADLINE)        # one bound for the whole probe
            ok, detail = code == 200, f'HTTP {code}'
        except httpx.HTTPError as exc:
            # Only the exception class: messages can carry addresses, never credentials, but keep it short.
            ok, detail = False, type(exc).__name__
        except asyncio.TimeoutError:
            ok, detail = False, 'Timeout'
        previous = self.status
        if ok:
            self.failures, self.status, self.detail, self.last_ok_at = 0, 'ok', None, self.checked_at
            if previous == 'down':
                log.warning('Camera relay recovered')
        else:
            self.failures += 1
            self.detail = detail
            if self.failures >= FAILURES_BEFORE_DOWN:
                self.status = 'down'
                if previous != 'down':
                    log.error('Camera relay unreachable (%s). If the relay container is running, restart it: '
                              'docker restart <project>-camera-1. See docs/OPERATIONS.md', detail)
            elif previous == 'unknown':
                self.status = 'unknown'
        return self.status

    async def _run(self):
        while True:
            try:
                await self.probe()
            except Exception:                       # never let monitoring take the app down
                log.exception('Camera relay probe failed')
            await asyncio.sleep(self._interval)

    def start(self):
        if self._url() is not None and self._task is None:
            self._task = asyncio.create_task(self._run(), name='camera-relay-monitor')

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
