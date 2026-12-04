Filament presets used as parser fixtures: authored synthetic samples for fictitious products ("Sample Matte
PLA" and "Sample Silk PLA" by a fictitious vendor) on a test K2 printer with a 0.4 mm nozzle.

- `orcaslicer-example-pla-k2.json`: OrcaSlicer format (per-extruder arrays).
- `crealityprint-example-pla-k2-0.4.json`: Creality Print format (scalars).

Only the setting key names (the file format) follow the slicers; every name, identifier, value and G-code line was
written for these tests. Both keep the cases the parser must handle: `nil` (inherited) values, a disabled pressure
advance, start and end G-code, and the compatible printer list. Test data only; not shipped in the image.
