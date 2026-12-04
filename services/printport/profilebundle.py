"""Profile sets: a machine, process and filament profile exported together for one slicer.

Native bundles follow the slicers' own "Printer config bundle" format, as written by
``CreatePresetsDialog::export_presets`` and read by ``PresetBundle::import_presets`` (OrcaSlicer v2.5.3,
Creality Print eda82ef): a ZIP named ``<printer>.orca_printer`` / ``<printer>.creality_printer`` with
``printer/``, ``filament/`` and ``process/`` JSON presets and a ``bundle_structure.json`` index. Both slicers
flatten paths on import and import every JSON preset in the archive, so the archive holds only presets and the
index (Printport's manifest rides inside the index under ``printport``). Both need a printer preset, so a set
without a machine profile is offered as a plain ZIP of the individual files with import instructions.
"""
from __future__ import annotations

import io
import json
import re
import time
import zipfile

NATIVE_EXT = {'orcaslicer': '.orca_printer', 'crealityprint': '.creality_printer'}
SLICER = {'orcaslicer': 'OrcaSlicer', 'crealityprint': 'Creality Print'}
FOLDER = {'machine': 'printer', 'filament': 'filament', 'process': 'process'}
ORDER = ('machine', 'filament', 'process')


def _safe(name: str, limit: int = 80) -> str:
    return re.sub(r'[^A-Za-z0-9 ._@+()-]', '-', name or '').strip(' .')[:limit] or 'printport'


def native_support(fmt: str, kinds: set[str]) -> dict:
    if 'machine' not in kinds:
        return {'supported': False, 'extension': NATIVE_EXT[fmt],
                'reason': f'A {SLICER[fmt]} printer bundle must contain a machine (printer) preset. Add a machine profile, '
                          'or download the ZIP of individual files.'}
    return {'supported': True, 'extension': NATIVE_EXT[fmt], 'reason': None}


def instructions(fmt: str, native: bool) -> list[str]:
    s = SLICER[fmt]
    if native:
        return [f'Open {s} on your computer.',
                f'Choose File → Import → Import Configs… and select the {NATIVE_EXT[fmt]} file.',
                f'{s} adds the printer, filament and process presets as user presets. If a preset with the same name '
                'exists, it asks before replacing it.',
                'Select the imported printer, then the filament and process, and check the values before slicing.']
    return [f'Unzip the archive. Open {s} on your computer.',
            f'Choose File → Import → Import Configs…, select the JSON files from the machine folder (if present) first, '
            'then filament, then process.',
            f'{s} imports only presets whose parent preset and printer it recognises; it reports how many were imported.',
            'Select the printer, filament and process, and check the values before slicing.',
            'Printport never sends these presets to a printer and never starts a print.']


def _unique(entries: list[dict]) -> None:
    seen: set[str] = set()
    for e in entries:
        name = e['file_name']
        if name.lower() in seen:     # the slicers flatten folders on import, so names must differ across kinds
            stem = name[:-5] if name.endswith('.json') else name
            name = f'{stem} [{e["kind"]}].json'
        seen.add(name.lower())
        e['file_name'] = name


def readme(fmt: str, manifest: dict) -> str:
    lines = [f'Printport profile set for {SLICER[fmt]}', '=' * 40, '', f'Exported: {manifest["exported_at"]}', '']
    for p in manifest['profiles']:
        lines.append(f'{p["kind"].capitalize()}: {p["name"]} (Printport version {p["version"]}, {p["state"]}; '
                     f'calibration: {p["calibration"]["summary"]}) -> {p["file"]}; parent preset: {p["parent"] or "none"}')
    lines += ['', 'Compatibility', '-------------']
    lines += [f'[{c["level"].upper()}] {c["message"]}' for c in manifest['compatibility']] or ['No issues found.']
    if manifest.get('corrections'):
        lines += ['', 'Corrections you approved (in these files only; the Printport profiles are unchanged)', '-' * 40]
        lines += [f'{c["profile"]}: {c["key"]} {c["from"]} -> {c["to"]} (accepted range {c["range"]})' for c in manifest['corrections']]
    open_issues = [(p['name'], i) for p in manifest['profiles'] for i in p['preflight']['issues'] if i['key'] not in p.get('corrected', [])]
    if open_issues:
        lines += ['', 'Known slicer issues not corrected', '-' * 33]
        lines += [f'{n}: {i["key"]} = {i["display"]} ({i["origin"]["label"]}); {i["slicer"]} accepts {i["range_text"]}. {i["effect"]}'
                  for n, i in open_issues]
    lines += ['', 'How to import', '-------------']
    lines += [f'{n}. {t}' for n, t in enumerate(instructions(fmt, False), 1)]
    lines += ['', 'For the same slicer, custom G-code and other imported settings that Printport does not manage are written '
              'back as imported, except where a correction listed above was approved. A conversion to another slicer '
              'leaves out settings that only the original slicer understands.', '']
    return '\n'.join(lines)


def build(fmt: str, packaging: str, entries: list[dict], manifest: dict) -> tuple[bytes, str]:
    """entries: [{'kind', 'name', 'file_name', 'data'}] -> (archive bytes, download file name)."""
    entries = sorted(entries, key=lambda e: ORDER.index(e['kind']))
    _unique(entries)
    final = {e['kind']: e['file_name'] for e in entries}     # the manifest and README name the files as written
    manifest = {**manifest, 'profiles': [{**p, 'file': final.get(p.get('kind'), p.get('file'))}
                                         for p in manifest.get('profiles', [])]}
    buf = io.BytesIO()
    machine = next((e for e in entries if e['kind'] == 'machine'), None)
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        if packaging == 'native':
            if machine is None:
                raise ValueError(native_support(fmt, set())['reason'])
            structure = {'version': '', 'bundle_id': _safe(f'printport_{machine["name"]}_{int(time.time())}', 120),
                         'bundle_type': 'printer config bundle', 'printer_preset_name': machine['data'].get('name') or machine['name'],
                         'printer_config': [], 'filament_config': [], 'process_config': [], 'printport': manifest}
            for e in entries:
                path = f'{FOLDER[e["kind"]]}/{e["file_name"]}'
                z.writestr(path, json.dumps(e['data'], indent=4, ensure_ascii=False))
                structure[{'machine': 'printer_config', 'filament': 'filament_config', 'process': 'process_config'}[e['kind']]].append(path)
            z.writestr('bundle_structure.json', json.dumps(structure, ensure_ascii=False))
            name = _safe(machine['data'].get('name') or machine['name']) + NATIVE_EXT[fmt]
        else:
            top = _safe(f'Printport {(machine or entries[0])["name"]} ({SLICER[fmt]})')
            for e in entries:
                z.writestr(f'{top}/{e["kind"]}/{e["file_name"]}', json.dumps(e['data'], indent=4, ensure_ascii=False))
            z.writestr(f'{top}/README.txt', readme(fmt, manifest))
            z.writestr(f'{top}/printport-bundle.json', json.dumps(manifest, indent=1, ensure_ascii=False, default=str))
            name = f'{top}.zip'
    return buf.getvalue(), name        # after close(): the central directory is written
