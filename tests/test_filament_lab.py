import sqlite3
import unittest
from services.filament_lab.inventory import Inventory


class IsolatedInventoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.inventory = Inventory(self.db)
        self.product = {'name':'Fixture PLA', 'manufacturer':'Fixture Co', 'material':'PLA'}

    def tearDown(self):
        self.db.close()

    def test_repeat_barcode_and_multiple_unique_spools(self):
        ids = self.inventory.register(self.product, '12345', 3, '21.50', 'Shelf A')
        self.assertEqual(len(set(ids)), 3)
        existing = self.inventory.lookup('12345')
        self.assertEqual(existing['name'], 'Fixture PLA')
        self.inventory.register(existing, '12345', 1, '', '')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM products').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM spools').fetchone()[0], 4)

    def test_collision_and_invalid_quantity_leave_inventory_untouched(self):
        self.inventory.register(self.product, '12345', 1, '', '')
        for product, quantity in [(self.product, 1), (self.product, 0)]:
            with self.assertRaises(ValueError):
                self.inventory.register(product, '12345', quantity, '', '')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM spools').fetchone()[0], 1)

class CatalogTests(unittest.TestCase):
    def test_search_uses_catalog_fields_and_caches(self):
        import io, json
        from services.filament_lab.catalog import SpoolmanDB
        calls = []
        class Response(io.BytesIO):
            pass
        def open_fixture(request, timeout):
            calls.append(request.full_url)
            return Response(json.dumps([{'id':'f1','manufacturer':'Example','name':'Ocean',
                                        'material':'PLA','color_hex':'0000ff'}]).encode())
        catalog = SpoolmanDB(opener=open_fixture, clock=lambda: 100)
        self.assertEqual(catalog.search('example pla')[0]['name'], 'Ocean')
        self.assertEqual(catalog.search('123456789012'), [])
        self.assertEqual(len(calls), 1)

class ExistingProductTests(unittest.TestCase):
    def test_new_spool_does_not_silently_change_existing_product(self):
        db = sqlite3.connect(':memory:')
        inventory = Inventory(db)
        inventory.register({'name':'Original', 'manufacturer':'Example', 'material':'PLA'}, '123', 1, '', '')
        product = inventory.lookup('123')
        product['name'] = 'Changed in preview'
        with self.assertRaises(ValueError):
            inventory.register(product, '123', 1, '', '')
        with self.assertRaises(ValueError):
            inventory.register(product, '', 1, '', '')
        self.assertEqual(inventory.lookup('123')['name'], 'Original')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM spools').fetchone()[0], 1)
        db.close()

class OpenFilamentDatabaseTests(unittest.TestCase):
    def test_exact_gtin_ambiguous_results_cached_and_invalid_ignored(self):
        import io, lzma
        from services.filament_lab.catalog import OpenFilamentDatabase
        source = sqlite3.connect(':memory:')
        source.executescript('''
            CREATE TABLE brand (id TEXT, name TEXT);
            CREATE TABLE filament (id TEXT, brand_id TEXT, name TEXT, material TEXT, density REAL, discontinued INTEGER);
            CREATE TABLE variant (id TEXT, filament_id TEXT, name TEXT, color_hex TEXT, discontinued INTEGER);
            CREATE TABLE size (id TEXT, variant_id TEXT, diameter REAL, filament_weight REAL, gtin TEXT, discontinued INTEGER);
            INSERT INTO brand VALUES ('brand', 'Example');
            INSERT INTO filament VALUES ('f', 'brand', 'Basic', 'PLA', 1.24, 0);
            INSERT INTO variant VALUES ('v', 'f', 'Blue', '#123456', 0);
            INSERT INTO size VALUES ('s1', 'v', 1.75, 1000, '123456789012', 0);
            INSERT INTO size VALUES ('s2', 'v', 1.75, 500, '123456789012', 0);
            INSERT INTO size VALUES ('s3', 'v', 1.75, 1000, '123456789013', 1);
        ''')
        raw = lzma.compress(source.serialize())
        source.close()
        calls = []
        def opener(request, timeout):
            calls.append(request.full_url)
            return io.BytesIO(raw)
        catalog = OpenFilamentDatabase(opener=opener, clock=lambda: 100)
        self.assertEqual(catalog.barcode('bad'), [])
        records = catalog.barcode('123456789012')
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]['manufacturer'], 'Example')
        self.assertEqual(records[0]['provenance'], 'Open Filament Database')
        self.assertEqual(catalog.barcode('123456789013'), [])
        self.assertEqual(len(calls), 1)

    def test_rejects_truncated_or_oversized_snapshot(self):
        import io, lzma
        from services.filament_lab.catalog import OpenFilamentDatabase
        raw = lzma.compress(b'x' * 100)
        catalog = OpenFilamentDatabase(opener=lambda req, timeout: io.BytesIO(raw[:-2]))
        with self.assertRaises(ValueError): catalog.barcode('12345678')
        catalog = OpenFilamentDatabase(opener=lambda req, timeout: io.BytesIO(raw))
        catalog.MAX_DATABASE = 10
        with self.assertRaises(ValueError): catalog.barcode('12345678')
