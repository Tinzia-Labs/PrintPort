"""Bounded read-only catalog lookup; never infer a barcode match from a name."""
import json
import time
from urllib.request import Request, urlopen

SPOOLMANDB = 'https://donkie.github.io/SpoolmanDB/filaments.json'
MAX_BYTES = 12 * 1024 * 1024


class SpoolmanDB:
    def __init__(self, opener=urlopen, clock=time.monotonic):
        self.opener, self.clock = opener, clock
        self.records, self.expires = None, 0

    def search(self, query):
        words = query.casefold().split()
        if not words or len(query) > 120:
            return []
        if self.records is None or self.clock() >= self.expires:
            request = Request(SPOOLMANDB, headers={'Accept': 'application/json', 'User-Agent': 'Printport (+https://github.com/Tinzia-Labs/PrintPort)'})
            with self.opener(request, timeout=8) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError('Catalog exceeds size limit')
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError('Invalid catalog')
            self.records = [r for r in parsed if isinstance(r, dict)]
            self.expires = self.clock() + 3600
        matches = []
        for record in self.records:
            values = [record.get(k) for k in ('manufacturer', 'name', 'material')]
            if not all(isinstance(v, str) and v for v in values):
                continue
            if not all(word in ' '.join(values).casefold() for word in words):
                continue
            matches.append({'name': values[1], 'manufacturer': values[0], 'material': values[2],
                            'color': record.get('color_hex'), 'provenance': 'SpoolmanDB',
                            'source_id': record.get('id'), 'diameter': record.get('diameter'),
                            'density': record.get('density'), 'extruder_temp': record.get('extruder_temp'),
                            'bed_temp': record.get('bed_temp')})
            if len(matches) == 20:
                break
        return matches


class OpenFilamentDatabase:
    """Read the published compressed SQLite dataset, cached in memory.

    Barcode matches are exact and may be ambiguous. No cached snapshot is
    written into the user's inventory database.
    """
    URL = 'https://api.openfilamentdatabase.org/sqlite/filaments.db.xz'
    MAX_COMPRESSED = 8 * 1024 * 1024
    MAX_DATABASE = 40 * 1024 * 1024

    def __init__(self, opener=urlopen, clock=time.monotonic):
        self.opener, self.clock = opener, clock
        self.db, self.expires = None, 0

    def _load(self):
        import lzma
        import sqlite3
        request = Request(self.URL, headers={'Accept': 'application/x-xz', 'User-Agent': 'Printport (+https://github.com/Tinzia-Labs/PrintPort)'})
        with self.opener(request, timeout=12) as response:
            raw = response.read(self.MAX_COMPRESSED + 1)
        if len(raw) > self.MAX_COMPRESSED:
            raise ValueError('Open Filament Database download exceeds limit')
        decoder = lzma.LZMADecompressor(memlimit=64 * 1024 * 1024)
        try:
            data = decoder.decompress(raw, max_length=self.MAX_DATABASE + 1)
        except lzma.LZMAError as exc:
            raise ValueError('Invalid Open Filament Database archive') from exc
        if len(data) > self.MAX_DATABASE or not decoder.eof or decoder.unused_data:
            raise ValueError('Open Filament Database archive exceeds limit or is incomplete')
        db = sqlite3.connect(':memory:')
        try:
            db.deserialize(data)
            db.enable_load_extension(False)
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            db.execute('SELECT gtin FROM size LIMIT 1').fetchone()
        except sqlite3.DatabaseError as exc:
            db.close()
            raise ValueError('Invalid Open Filament Database snapshot') from exc
        if self.db is not None:
            self.db.close()
        self.db, self.expires = db, self.clock() + 3600

    def barcode(self, barcode):
        if not isinstance(barcode, str) or not barcode.isascii() or not barcode.isdigit() or not 8 <= len(barcode) <= 14:
            return []
        if self.db is None or self.clock() >= self.expires:
            self._load()
        rows = self.db.execute('''SELECT b.name,f.name,f.material,v.name,v.color_hex,
                   f.density,s.diameter,s.filament_weight,f.id,v.id,s.id
            FROM size s JOIN variant v ON v.id=s.variant_id
            JOIN filament f ON f.id=v.filament_id JOIN brand b ON b.id=f.brand_id
            WHERE s.gtin=? AND COALESCE(s.discontinued,0)=0
              AND COALESCE(v.discontinued,0)=0 AND COALESCE(f.discontinued,0)=0
            LIMIT 21''', (barcode,)).fetchall()
        return [{'manufacturer': b, 'name': f'{name} {variant}'.strip(), 'material': material,
                 'color': color, 'density': density, 'diameter': diameter, 'weight': weight,
                 'source_id': size_id, 'filament_id': filament_id, 'variant_id': variant_id, 'gtin': barcode,
                 'provenance': 'Open Filament Database', 'source_url': self.URL}
                for b, name, material, variant, color, density, diameter, weight, filament_id, variant_id, size_id in rows]


# -- specification search (Open Filament Database, MIT licensed) -----------------------
OFD_ATTRIBUTION = 'Open Filament Database (openfilamentdatabase.org), MIT licence'
_SPEC_COLUMNS = {
    'nozzle_temp_min': 'min_print_temperature', 'nozzle_temp_max': 'max_print_temperature',
    'bed_temp_min': 'min_bed_temperature', 'bed_temp_max': 'max_bed_temperature',
    'chamber_temp': 'chamber_temperature', 'print_speed_min': 'min_print_speed', 'print_speed_max': 'max_print_speed',
    'max_volumetric_speed': 'max_volumetric_speed', 'fan_min': 'min_fan_speed', 'fan_max': 'max_fan_speed',
    'drying_temp': 'dry_temperature', 'drying_hours': 'dry_time', 'enclosure': 'enclosure',
    'min_nozzle_diameter': 'min_nozzle_diameter', 'data_sheet_url': 'data_sheet_url',
    'safety_sheet_url': 'safety_sheet_url',
}


def _key(text):
    return ''.join(ch for ch in (text or '').casefold() if ch.isalnum())


def _words(text):
    import re
    return {w for w in re.split(r'[^0-9a-z+]+', (text or '').casefold()) if w}


def _hex_distance(a, b):
    try:
        a, b = int(a.lstrip('#'), 16), int(b.lstrip('#'), 16)
    except (AttributeError, ValueError):
        return None
    return sum(abs(((a >> s) & 255) - ((b >> s) & 255)) for s in (16, 8, 0))


def _ofd_search(self, manufacturer=None, name=None, material=None, color_hex=None, color_name=None,
                net_weight=None, diameter=None, limit=8):
    """Best variant-level matches with the product's published specifications.

    Matching is by brand, then material and name words, then colour. A match is a
    candidate for a person to confirm, never an automatic identification."""
    brand_key = _key(manufacturer)
    if not brand_key:
        return []
    if self.db is None or self.clock() >= self.expires:
        self._load()
    brands = [(bid, bname) for bid, bname in self.db.execute('SELECT id, name FROM brand')
              if _key(bname) and (_key(bname) == brand_key or (len(brand_key) >= 4 and (
                  brand_key in _key(bname) or _key(bname) in brand_key)))]
    if not brands:
        return []
    cols = ', '.join(f'f.{c}' for c in _SPEC_COLUMNS.values())
    want_words = _words(name) | _words(material)
    want_material = _key(material)
    results = []
    for bid, bname in brands:
        rows = self.db.execute(f'''SELECT f.id, f.name, f.material, f.density, f.slicer_settings, {cols}
                                   FROM filament f WHERE f.brand_id=? AND COALESCE(f.discontinued,0)=0''', (bid,)).fetchall()
        for row in rows:
            fid, fname, fmat, density, slicer = row[:5]
            spec_values = dict(zip(_SPEC_COLUMNS, row[5:]))
            name_words = _words(fname) | _words(fmat)
            score = 3.0 if _key(bname) == brand_key else 2.0
            if want_material and _key(fmat) == want_material:
                score += 2
            elif want_material and (want_material in _key(fname) or _key(fmat) in want_material):
                score += 1
            elif want_material:
                score -= 2
            overlap = len(want_words & name_words)
            score += overlap - 0.25 * len(name_words - want_words)
            variants = self.db.execute('SELECT id, name, color_hex FROM variant WHERE filament_id=? '
                                       'AND COALESCE(discontinued,0)=0', (fid,)).fetchall()
            for vid, vname, vhex in variants:
                vscore = score
                dist = _hex_distance(vhex, color_hex) if color_hex else None
                if dist is not None:
                    vscore += 2 if dist < 30 else 1 if dist < 90 else -0.5
                if color_name and _key(color_name) == _key(vname):
                    vscore += 3            # the manufacturer's exact colour name ("Technology Blue")
                elif color_name and _words(color_name) & _words(vname):
                    vscore += 1            # shares a word only ("Blue", "Transparent Blue")
                results.append((vscore, fid, vid, bname, fname, fmat, vname, vhex, density, slicer, spec_values))
    results.sort(key=lambda r: -r[0])
    out = []
    import json as _json
    for vscore, fid, vid, bname, fname, fmat, vname, vhex, density, slicer, spec_values in results[:limit]:
        sizes = self.db.execute('SELECT filament_weight, diameter, empty_spool_weight, gtin, article_number FROM size '
                                'WHERE variant_id=? AND COALESCE(discontinued,0)=0', (vid,)).fetchall()
        want_d = diameter or 1.75
        sizes.sort(key=lambda s: (abs((s[1] or 0) - want_d), abs((s[0] or 0) - (net_weight or 1000))))
        size = sizes[0] if sizes else (None, None, None, None, None)
        try:
            slicer_settings = _json.loads(slicer) if slicer else None
        except ValueError:
            slicer_settings = None
        out.append({'provenance': 'Open Filament Database', 'attribution': OFD_ATTRIBUTION,
                    'source_url': 'https://openfilamentdatabase.org', 'score': round(vscore, 2),
                    'filament_id': fid, 'variant_id': vid, 'manufacturer': bname, 'name': fname,
                    'material': fmat, 'color_name': vname, 'color': (vhex or '').lstrip('#').upper() or None,
                    'density': density, 'weight': size[0], 'diameter': size[1], 'spool_weight': size[2],
                    'gtin': size[3], 'article_number': size[4],
                    'specs': {k: v for k, v in spec_values.items() if v not in (None, '')},
                    'slicer_settings': slicer_settings})
    return out


OpenFilamentDatabase.search = _ofd_search
