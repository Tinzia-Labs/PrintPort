Printer payload fixtures for adapter tests.

- `bambu_x1c_pushall.json`: shape of a Bambu Lab LAN MQTT `push_status` report (field names as published by the
  printer firmware and documented by the community OpenBambuAPI project); values are illustrative, not captured.
- `klipper_happy_hare.json`, `klipper_afc.json`, `klipper_ace.json`: Moonraker `objects/query` status for the
  Happy Hare, Armored Turtle AFC and ValgACE/BunnyACE Klipper modules, following their published `get_status` fields.
- `prusalink_status.json`: PrusaLink `/api/v1/status` (OpenAPI field names).
- `k2_cfs_box_fw153.json`: the Moonraker `box` object of a Creality K2 with a CFS (firmware 1.5.x); invented values
  in the reported shape.

These are fixture tests. None of these systems has been physically validated with Printport yet.
