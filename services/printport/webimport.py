"""Fetch a product page safely and extract filament facts.

Remote pages are untrusted:
* only http(s) on ports 80/443, no credentials in the URL, at most 3 redirects, each
  re-validated; every hop must resolve to public addresses only, and each connection is
  made to an address checked at that moment (host name kept for Host and TLS), so a name
  that resolves differently later (DNS rebinding) never reaches a private address;
* at most 2 MB of HTML/text, 12 s for the whole import; no cookies, no proxy environment;
* scripts and styles are discarded; only JSON-LD Product data, meta tags and visible
  text (truncated) are kept, and that text is passed to the model as data, never as
  instructions.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 12000
UA = 'Printport/1.0 (filament product import)'


class ImportRejected(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split('%')[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


def check_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2000:
        raise ImportRejected(400, 'Enter a product page URL')
    try:
        parts = urlsplit(url.strip())
        port = parts.port                                  # an invalid port or bracketed host raises here
    except ValueError:
        raise ImportRejected(400, 'Enter a valid product page URL') from None
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
        raise ImportRejected(400, 'Enter a plain http(s) product page URL')
    if port not in (None, 80, 443):
        raise ImportRejected(400, 'Only standard web ports are allowed')
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ImportRejected(400, 'That address does not resolve') from exc
    if not infos or not all(_public(i[4][0]) for i in infos):
        raise ImportRejected(400, 'Only public web addresses can be imported')
    return url.strip()


class PublicTransport(httpx.AsyncBaseTransport):
    """Connects only to an address resolved and checked for this request."""

    def __init__(self, inner: httpx.AsyncBaseTransport | None = None):
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        import asyncio
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == 'https' else 80)
        try:
            ips = [str(ipaddress.ip_address(host))]
        except ValueError:
            try:
                infos = await asyncio.get_running_loop().getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
            except OSError as exc:
                raise ImportRejected(400, 'That address does not resolve') from exc
            ips = [i[4][0].split('%')[0] for i in infos]
        if not ips or not all(_public(ip) for ip in ips):
            raise ImportRejected(400, 'Only public web addresses can be imported')
        if ips[0] != host:
            netloc = f'[{host}]' if ':' in host else host
            request.headers.setdefault('Host', f'{netloc}:{request.url.port}' if request.url.port else netloc)
            request.url = request.url.copy_with(host=ips[0])
            if request.url.scheme == 'https':
                request.extensions = {**request.extensions, 'sni_hostname': host}
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


DEADLINE = 12


async def fetch(url: str, transport: httpx.AsyncBaseTransport | None = None) -> tuple[str, str]:
    """Return (final_url, html), within one deadline for all redirects and the body. Raises ImportRejected."""
    import asyncio
    try:
        return await asyncio.wait_for(_fetch(url, transport), DEADLINE)
    except asyncio.TimeoutError as exc:
        raise ImportRejected(504, 'The page took too long to load') from exc


async def _fetch(url: str, transport: httpx.AsyncBaseTransport | None) -> tuple[str, str]:
    # check_url resolves names with the blocking resolver: run it in a worker thread, so a slow DNS answer
    # neither stalls other requests nor escapes the import deadline
    current = await asyncio.to_thread(check_url, url)
    async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=5), follow_redirects=False, trust_env=False,
                                 headers={'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml,text/plain'},
                                 transport=PublicTransport(transport)) as client:
        for _ in range(4):
            client.cookies.clear()               # no cookies: a Set-Cookie from one hop never reaches the next
            try:
                async with client.stream('GET', current) as resp:
                    stream = resp.extensions.get('network_stream')
                    peer = stream.get_extra_info('server_addr') if stream is not None else None
                    if peer and not _public(str(peer[0])):
                        raise ImportRejected(400, 'Only public web addresses can be imported')
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get('location')
                        if not location:
                            raise ImportRejected(502, 'The page redirected without a target')
                        current = await asyncio.to_thread(check_url, urljoin(current, location))
                        continue
                    if resp.status_code != 200:
                        raise ImportRejected(502, f'The page answered {resp.status_code}')
                    ctype = resp.headers.get('content-type', '').split(';')[0].strip().lower()
                    if ctype not in ('text/html', 'application/xhtml+xml', 'text/plain'):
                        raise ImportRejected(415, 'That URL is not a web page')
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise ImportRejected(413, 'The page is too large')
                    return current, body.decode(resp.encoding or 'utf-8', errors='replace')
            except httpx.TimeoutException as exc:
                raise ImportRejected(504, 'The page took too long to load') from exc
            except httpx.HTTPError as exc:
                raise ImportRejected(502, 'The page could not be loaded') from exc
    raise ImportRejected(502, 'Too many redirects')


class _Extract(HTMLParser):
    SKIP = {'script', 'style', 'noscript', 'svg', 'template', 'iframe'}
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.ld: list[str] = []
        self.meta: dict[str, str] = {}
        self.title = ''
        self._stack: list[str] = []
        self._ld = False
        self._title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'script' and (a.get('type') or '').lower() == 'application/ld+json':
            self._ld = True
            self.ld.append('')
        if tag == 'meta':
            key = (a.get('property') or a.get('name') or a.get('itemprop') or '').lower()
            if key and a.get('content') and (key.startswith(('og:', 'product:')) or key in (
                    'description', 'gtin13', 'gtin', 'sku', 'brand', 'color')):
                self.meta[key] = a['content'][:500]
        if tag == 'title':
            self._title = True
        if tag not in self.VOID:                 # void elements have no end tag and never enclose text
            self._stack.append(tag)

    def handle_endtag(self, tag):
        if tag == 'script':
            self._ld = False
        if tag == 'title':
            self._title = False
        # an end tag closes the most recent open element of that name and anything left unclosed inside it
        # (HTML allows <p> or <li> without an end tag), so a skipped <template> always ends at </template>
        if tag in self._stack:
            del self._stack[len(self._stack) - 1 - self._stack[::-1].index(tag):]

    def handle_data(self, data):
        if self._ld:
            self.ld[-1] += data
            return
        if self._title:
            self.title += data
        if any(t in self.SKIP for t in self._stack):
            return
        data = data.strip()
        if data:
            self.text.append(data)


def _products(node, out):
    if isinstance(node, list):
        for n in node:
            _products(n, out)
    elif isinstance(node, dict):
        kind = node.get('@type')
        kinds = kind if isinstance(kind, list) else [kind]
        if 'Product' in kinds or 'ProductGroup' in kinds:
            out.append(node)
        for key in ('@graph', 'hasVariant', 'mainEntity'):
            if key in node:
                _products(node[key], out)


def extract(html: str) -> dict:
    p = _Extract()
    try:
        p.feed(html)
    except Exception:  # malformed HTML: keep what was parsed
        pass
    products: list[dict] = []
    for raw in p.ld:
        try:
            _products(json.loads(raw), products)
        except ValueError:
            continue
    facts = {}
    if products:
        prod = products[0]
        brand = prod.get('brand')
        offers = prod.get('offers')
        offer = offers[0] if isinstance(offers, list) and offers else offers if isinstance(offers, dict) else {}
        facts = {'name': prod.get('name'), 'brand': brand.get('name') if isinstance(brand, dict) else brand,
                 'color': prod.get('color'), 'sku': prod.get('sku'),
                 'gtin': prod.get('gtin13') or prod.get('gtin') or prod.get('gtin12'),
                 'description': (prod.get('description') or '')[:1500] if isinstance(prod.get('description'), str) else None,
                 'price': offer.get('price') if isinstance(offer, dict) else None,
                 'currency': offer.get('priceCurrency') if isinstance(offer, dict) else None,
                 'weight': (prod.get('weight') or {}).get('value') if isinstance(prod.get('weight'), dict) else prod.get('weight')}
        facts = {k: v for k, v in facts.items() if isinstance(v, (str, int, float)) and str(v).strip()}
    text = re.sub(r'\s+', ' ', ' '.join(p.text))[:MAX_TEXT]
    return {'title': p.title.strip()[:300], 'meta': p.meta, 'product': facts, 'text': text}
