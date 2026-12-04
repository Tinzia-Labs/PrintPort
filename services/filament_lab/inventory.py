"""Local fixture inventory for developing the scan-first workflow.

This module does not connect to Spoolman or a printer. A production writer
requires a separate adapter, authorization, and recovery design.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal, InvalidOperation


class Inventory:
    def __init__(self, connection: sqlite3.Connection):
        self.db = connection
        self.db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, manufacturer TEXT NOT NULL,
                material TEXT NOT NULL, color TEXT, provenance TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS barcodes (
                barcode TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id)
            );
            CREATE TABLE IF NOT EXISTS spools (
                id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id),
                price TEXT, location TEXT NOT NULL DEFAULT ''
            );
        ''')

    def lookup(self, barcode: str) -> dict | None:
        row = self.db.execute('''SELECT p.id,p.name,p.manufacturer,p.material,p.color,p.provenance
            FROM products p JOIN barcodes b ON b.product_id=p.id WHERE b.barcode=?''',
            (barcode.strip(),)).fetchone()
        if not row:
            return None
        return dict(zip(('id', 'name', 'manufacturer', 'material', 'color', 'provenance'), row))

    def register(self, product: dict, barcode: str, quantity: int, price: str, location: str) -> list[str]:
        if type(quantity) is not int or not 1 <= quantity <= 100:
            raise ValueError('Quantity must be between 1 and 100')
        if not all(str(product.get(k, '')).strip() for k in ('name', 'manufacturer', 'material')):
            raise ValueError('Name, manufacturer and material are required')
        if price:
            try:
                amount = Decimal(price)
                if not amount.is_finite() or amount < 0:
                    raise ValueError('Price must be a non-negative amount')
            except InvalidOperation as exc:
                raise ValueError('Price must be a non-negative amount') from exc
        barcode = barcode.strip()
        existing = self.lookup(barcode) if barcode else None
        product_id = product.get('id') or str(uuid.uuid4())
        if existing and existing['id'] != product_id:
            raise ValueError('Barcode is already associated with another product')
        stored = self.db.execute('SELECT name,manufacturer,material,color FROM products WHERE id=?',
                                 (product_id,)).fetchone()
        if stored:
            known = dict(zip(('name', 'manufacturer', 'material', 'color'), stored))
            for key in ('name', 'manufacturer', 'material', 'color'):
                if (product.get(key) or '').strip() != (known.get(key) or '').strip():
                    raise ValueError('Existing product details cannot be changed while adding spools')
        spool_ids = [str(uuid.uuid4()) for _ in range(quantity)]
        with self.db:
            self.db.execute('''INSERT INTO products (id,name,manufacturer,material,color,provenance)
                VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING''', (product_id, product['name'].strip(),
                product['manufacturer'].strip(), product['material'].strip(),
                product.get('color') or None, product.get('provenance') or 'manual'))
            if barcode:
                self.db.execute('INSERT OR IGNORE INTO barcodes VALUES (?,?)', (barcode, product_id))
            self.db.executemany('INSERT INTO spools VALUES (?,?,?,?)',
                                ((s, product_id, price or None, location.strip()) for s in spool_ids))
        return spool_ids
