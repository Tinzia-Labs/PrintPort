"""Developer center: locally served Swagger UI for both APIs, generated endpoint summary, API activity,
and the same authentication and scopes as every other request."""
from services.printport import developer
from tests.test_products import ProductEnv, W


class DeveloperCenterTests(ProductEnv):
    def token(self, *scopes):
        r = self.c.post('/api/tokens', json={'name': 'dev-test', 'scopes': list(scopes)}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        return {'Authorization': f'Bearer {r.json()["token"]}'}

    def test_docs_served_locally_with_strict_csp(self):
        for url, title in (('/api/printport/v1/docs', 'Printport API'), ('/api/v1/docs', 'Spoolman-compatible API')):
            r = self.c.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertIn(title, r.text)
            self.assertNotIn('cdn.jsdelivr', r.text)
            self.assertNotIn('fastapi.tiangolo.com', r.text)
            self.assertIn('/vendor/swagger-ui/swagger-ui-bundle.js', r.text)
            self.assertIn('X-Printport-Request', r.text)          # Try it out passes the CSRF check
            csp = r.headers['content-security-policy']
            self.assertIn("script-src 'self' 'nonce-", csp)
            self.assertIn("connect-src 'self'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(self.c.get('/vendor/swagger-ui/swagger-ui-bundle.js').status_code, 200)
        self.assertEqual(self.c.get('/vendor/swagger-ui/LICENSE').status_code, 404)
        self.assertEqual(self.c.get('/vendor/swagger-ui/..%2Fapp.js').status_code, 404)

    def test_docs_and_specs_need_authentication(self):
        read, printers = self.token('inventory:read'), self.token('printers:read')
        self.c.cookies.clear()                                                                    # signed out
        for url in ('/api/printport/v1/docs', '/api/v1/docs', '/api/printport/v1/openapi.json', '/api/v1/openapi.json',
                    '/api/developer/info'):
            self.assertEqual(self.c.get(url).status_code, 401, url)
        self.assertEqual(self.c.get('/api/printport/v1/openapi.json', headers=read).status_code, 200)
        self.assertEqual(self.c.get('/api/developer/info', headers=read).status_code, 401)        # session only
        self.assertEqual(self.c.get('/api/printport/v1/openapi.json', headers=printers).status_code, 401)
        # Try it out cannot reach a gated operation with a token lacking its scope
        self.assertEqual(self.c.put('/api/printport/v1/printers/x/light', json={'on': True}, headers=read).status_code, 401)

    def test_info_is_generated_from_served_endpoints(self):
        d = self.c.get('/api/developer/info').json()
        native, spoolman = d['apis']['native'], d['apis']['spoolman']
        self.assertEqual((native['title'], spoolman['title']), ('Printport API', 'Spoolman-compatible API'))
        self.assertGreater(native['count'], 10)
        self.assertGreater(spoolman['count'], 10)
        ops = {(o['method'], o['path']): o for o in native['operations']}
        self.assertEqual(ops[('PUT', '/printers/{printer_id}/light')]['scope'], 'printers:light')
        self.assertEqual(ops[('PUT', '/printers/{printer_id}/light')]['tag'], 'Lighting')
        self.assertEqual(ops[('GET', '/printers')]['scope'], 'printers:read')
        self.assertIsNone(ops[('POST', '/printers')]['scope'])                                   # session only
        sm = {(o['method'], o['path']): o for o in spoolman['operations']}
        self.assertEqual(sm[('GET', '/spool')]['scope'], 'inventory:read')
        self.assertEqual(sm[('POST', '/spool')]['scope'], 'inventory:write')
        self.assertEqual(set(d['scopes']), {'inventory:read', 'inventory:write', 'usage:manual', 'printers:read', 'printers:light'})
        self.assertIn('RFID programming', d['gated'])
        spec = self.c.get('/api/printport/v1/openapi.json').json()
        self.assertEqual(spec['servers'], [{'url': '/api/printport/v1'}])
        self.assertIn('Lighting', [t['name'] for t in spec['tags']])

    def test_activity_records_calls_without_secrets(self):
        developer.activity.items.clear()
        tok = self.token('inventory:read')
        self.c.get('/api/v1/spool/12345', headers=tok)
        self.c.get('/api/printport/v1/printers')
        recent = self.c.get('/api/developer/info').json()['activity']['recent']
        paths = [(r['method'], r['path'], r['client']) for r in recent]
        self.assertIn(('GET', '/api/v1/spool/{id}', 'token “dev-test”'), paths)
        self.assertIn(('GET', '/api/printport/v1/printers', 'session'), paths)
        self.assertNotIn(tok['Authorization'][7:], str(recent))
        self.assertNotIn('docs', str([r['path'] for r in recent]))


class ApplicationApiDocTests(ProductEnv):
    def test_every_application_route_is_documented(self):
        from services.printport import appdoc, app as preview
        routes = {f'{m} {r.path}' for r in appdoc.documented_routes(preview.app) for m in r.methods if m != 'HEAD'}
        self.assertEqual(sorted(routes - set(appdoc.OPS)), [], 'add these routes to appdoc.OPS')
        self.assertEqual(sorted(set(appdoc.OPS) - routes), [], 'OPS lists routes that are not served')
        tags = {t for t, _ in appdoc.TAGS}
        self.assertTrue(all(v[0] in tags for v in appdoc.OPS.values()))

    def test_application_spec_served_to_session_only(self):
        spec = self.c.get('/api/app/openapi.json').json()
        self.assertEqual(spec['info']['title'], 'Printport application API')
        names = [t['name'] for t in spec['tags']]
        for t in ('Inventory', 'Product specifications', 'Barcodes and RFID', 'AI research', 'Filament profiles',
                  'Calibrations', 'Labels', 'Printers and filament systems', 'Camera and lighting', 'Settings and integrations'):
            self.assertIn(t, names)
        op = spec['paths']['/api/ai/research/product']['post']
        self.assertEqual(op['tags'], ['AI research'])
        self.assertIn('example', op['requestBody']['content']['application/json'])
        self.assertIn('X-Printport-Request', [p['name'] for p in op['parameters']])
        self.assertEqual(self.c.get('/api/app/docs').status_code, 200)
        info = self.c.get('/api/developer/info').json()
        self.assertGreater(info['apis']['app']['count'], 80)
        r = self.c.post('/api/tokens', json={'name': 't', 'scopes': ['inventory:read']}, headers=W)
        tok = {'Authorization': f'Bearer {r.json()["token"]}'}
        self.c.cookies.clear()
        self.assertEqual(self.c.get('/api/app/openapi.json').status_code, 401)
        self.assertEqual(self.c.get('/api/app/openapi.json', headers=tok).status_code, 401)   # tokens not accepted
