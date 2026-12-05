"""Run isolated prototype: python -m services.filament_lab.server.

Loopback only, temporary fixture database, no production data or printer access.
"""
import json
import sqlite3
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from .inventory import Inventory
from .catalog import SpoolmanDB, OpenFilamentDatabase


class Handler(BaseHTTPRequestHandler):
    database = None
    catalog = SpoolmanDB()
    ofd = OpenFilamentDatabase()

    def respond(self, status, body, content_type='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path == '/':
            return self.respond(200, Path(__file__).with_name('index.html').read_bytes(), 'text/html; charset=utf-8')
        if path.path == '/vendor/zxing-browser-0.1.5.min.js':
            bundle = Path(__file__).with_name('vendor') / 'zxing-browser-0.1.5.min.js'
            return self.respond(200, bundle.read_bytes(), 'text/javascript; charset=utf-8')
        if path.path == '/api/catalog':
            query = parse_qs(path.query).get('q', [''])[0]
            try:
                return self.respond(200, {'products': self.catalog.search(query)})
            except (OSError, ValueError, json.JSONDecodeError):
                return self.respond(503, {'error': 'Catalog unavailable; use manual entry'})
        if path.path == '/api/printer':
            return self.respond(200, {
                'status': 'Unknown', 'progress': None,
                'temperatures': {key: {'actual': None, 'target': None} for key in ('nozzle', 'bed', 'chamber')},
                'slots': [{'label': label, 'state': 'Unknown'} for label in ('1A', '1B', '1C', '1D', 'SP')],
            })
        if path.path == '/api/lookup':
            barcode = parse_qs(path.query).get('barcode', [''])[0]
            with sqlite3.connect(self.database) as db:
                local = Inventory(db).lookup(barcode)
            if local:
                return self.respond(200, {'product': local, 'candidates': [], 'catalog_status': 'local'})
            try:
                candidates = self.ofd.barcode(barcode)
                return self.respond(200, {'product': None, 'candidates': candidates,
                                          'catalog_status': 'available'})
            except (OSError, ValueError, sqlite3.DatabaseError):
                return self.respond(200, {'product': None, 'candidates': [],
                                          'catalog_status': 'unavailable'})
        self.respond(404, {'error': 'Not found'})

    def do_POST(self):
        if self.path != '/api/register':
            return self.respond(404, {'error': 'Not found'})
        if self.headers.get('Origin') != 'http://127.0.0.1:18765' or self.headers.get('X-Fixture-Request') != '1':
            return self.respond(403, {'error': 'Invalid origin'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384:
                raise ValueError('Invalid request size')
            body = json.loads(self.rfile.read(length))
            product = body.get('product') if isinstance(body, dict) else None
            if not isinstance(product, dict) or not all(isinstance(product.get(k), str) and product[k].strip()
                                                         for k in ('manufacturer', 'name')):
                raise ValueError('product needs text manufacturer and name')
            if isinstance(body.get('quantity'), bool) or not isinstance(body.get('quantity'), int):
                raise ValueError('quantity must be a whole number')
            for k in ('barcode', 'location'):
                if not isinstance(body.get(k, ''), str):
                    raise ValueError(f'{k} must be text')
            if isinstance(body.get('price'), bool) or not isinstance(body.get('price', ''), (str, int, float)):
                raise ValueError('price must be text or a number')
            with sqlite3.connect(self.database) as db:
                ids = Inventory(db).register(product, body.get('barcode', ''),
                    body['quantity'], str(body.get('price', '')), body.get('location', ''))
            self.respond(201, {'spool_ids': ids})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self.respond(400, {'error': str(exc)})


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='printport-filament-fixture-') as directory:
        Handler.database = str(Path(directory) / 'fixture.sqlite3')
        with sqlite3.connect(Handler.database) as db:
            Inventory(db).register({'name': 'Sample PLA', 'manufacturer': 'Example', 'material': 'PLA',
                                    'color': 'Ocean blue', 'provenance': 'synthetic fixture'},
                                   '123456789012', 1, '', '')
        print('Isolated fixture only: http://127.0.0.1:18765', flush=True)
        HTTPServer(('127.0.0.1', 18765), Handler).serve_forever()
