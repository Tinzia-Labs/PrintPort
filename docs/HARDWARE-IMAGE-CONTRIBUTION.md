# Contributing hardware pictures

This guide is for adding a **bundled** picture to Printport, which every installation can show, and for
preparing your **own** photo of your printer or unit, which stays on your installation. The rules are enforced by
`tests/test_hardware_images.py`; a pull request that breaks them is not merged.

## 1. Decide which kind of picture it is

| Kind | Who may add it | Where it goes | Shown to |
|------|----------------|---------------|----------|
| Bundled photo | Anyone, with a licence from the allow-list (section 2) | `services/printport/static/hardware/community/` + catalogue | every installation, credited |
| Owner's photo | The owner of the device, for their own installation | Uploaded on the device's *Picture* dialog | that installation only |
| Manufacturer photo | Only with the manufacturer's written permission to redistribute | as a bundled photo, with the permission reference in `SOURCES.md` | every installation, credited |

Printport does **not** bundle manufacturer marketing photos, store photos or images taken from other websites.
If you have no licence for a photo, do not open a pull request with it: upload it on your own installation instead.

## 2. Licence

Allowed (the list in `services/printport/api_hardware.py`):

- **CC0** and **public domain** dedications (PDM);
- **CC BY** 2.0, 3.0 or 4.0;
- **CC BY-SA** 2.0, 3.0 or 4.0 (the adapted picture stays CC BY-SA, so say so in `changes`);
- **manufacturer-permission**, only with a written permission you have on file (quote the reference in `SOURCES.md`).

Not allowed: NC (non-commercial), ND (no derivatives) and "all rights reserved", whatever the source says.

Check the licence on the source page itself, not in a search snippet. Record the author as the source credits them,
and link to the original page.

## 3. Photo requirements

- **Subject:** the whole printer, or the whole unit (AMS, CFS, ACE, MMU) with every slot visible. Front or
  three-quarter view. The slots must be recognisable so that a filament overlay can sit on them.
- **Resolution:** at least 1200 px on the long side before resizing. The published picture is 1200 px or less on
  the long side (the Voron 2.4 picture is 1200 × 800, the AMS 900 × 590).
- **Sharpness and light:** in focus, no heavy shadow across the slots, no flash glare on the spools.
- **Background:** plain or a crop that removes the room. A transparent background is welcome where it looks right.
- **Excluded:** people and faces, reflections of people, serial numbers, QR codes, network names, IP addresses,
  printed or handwritten personal notes, and anything from a private room that identifies the owner.
- **Trademarks:** product names and logos may appear. Do not edit them out or add any mark of your own.

## 4. Remove metadata and resize

The file must contain pixels only. No EXIF (camera, GPS), XMP, ICC profile or comments. Re-encode to WebP:

```sh
# WebP, long side 1200 px, all metadata removed (libwebp tools)
convert in.jpg -resize '1200x1200>' tmp.png
cwebp -q 85 -metadata none tmp.png -o services/printport/static/hardware/community/<name>.webp
```

Check the result: `exiftool -a -G1 file.webp` should list no EXIF, XMP or ICC entries. The test suite checks the
same keys (EXIF, XMP and ICC profile) with Pillow. If you cropped, say so in `changes` (for example "cropped to the AMS module").

## 5. Slot anchors

An anchor is where the live filament overlay sits on a slot: the slot's colour, remaining amount, feeding state and
warnings appear there. Anchors are stored as fractions of the picture, so they work at any display size.

```json
{"x": 0.345, "y": 0.27, "r": 0.085}
```

- `x` and `y`: the **centre** of the slot as a fraction of the picture width and height, from 0 to 1 (top-left is 0, 0).
- `r`: the marker radius as a fraction of the **picture width** (0.07 is a marker about 14 % of the width across).
  Use the smallest radius that covers the spool or the slot opening.
- Order: the slots of the unit, left to right as the device numbers them (for an AMS: 1 to 4). The Live page
  labels them in that order.

To compute the values from pixels: `x = px / image_width`, `y = py / image_height`, `r = radius_px / image_width`.
Open the picture in the Printport dialog to confirm the positions: the pins appear in the order you click.

Rules: all values from 0 to 1 (`r` from 0.01 to 0.3); no more than 32 anchors. Give one anchor per slot the photo
shows, in slot order. A slot without an anchor is still listed under the picture, so nothing is hidden.

## 6. Add it to the catalogue

1. Add the file to `services/printport/static/hardware/community/`.
2. Add an entry to `services/printport/static/hardware/catalog.json`:

```json
{"id": "community/example-model", "kind": "printer", "title": "Example model",
 "match": ["\\bExample\\s*Model\\b"], "file": "community/example-model.webp", "width": 1200, "height": 800,
 "anchors": [],
 "credit": {"author": "Name as credited", "license": "CC-BY-SA-4.0",
            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
            "source": "https://commons.wikimedia.org/wiki/File:Example.jpg",
            "changes": "resized, metadata removed; licensed CC BY-SA 4.0 by the same terms"}}
```

- `kind` is `printer` (matched against the printer's name and model) or `unit` (matched against the unit kind, for
  example `bambu-ams`, `creality-cfs`).
- `match` is a list of regular expressions. Anchor the expression to the model you photographed: `Voron\s*2\.?4`
  matches "Voron 2.4" and "Voron 2.4 Stealthburner", not "Voron Trident". A photo that matches too widely shows the
  wrong printer.
- `width` and `height` must equal the file's pixel size.
- Add a row to `services/printport/static/hardware/SOURCES.md` with the same file name, author, licence, source and changes.

## 7. Tests and review

```sh
python -m unittest discover -s tests -t .
```

Add a matching assertion to `test_model_matching` for every new `match` expression, including one model that must
**not** match. The pull request should say what it photographs, the licence, and where the permission is recorded
(for a manufacturer photo).

## 8. Your own photos (for example K2 Plus and CFS)

Photos you take of your own printer or unit are not bundled. They are stored only on your installation:

1. Open the device's **Picture** dialog (the pencil on the printer picture, or **Picture** under a unit).
2. Choose **Upload a photo…** and pick a photo taken straight on, in good light, with every slot visible.
   Location and camera data are removed when it is stored.
3. Click the centre of each slot in order (slot 1 first). Adjust **Marker size** so the marker covers the spool,
   use **Reset slot positions** to start again, then **Save**.

For a Creality K2 Plus, take the printer photo from the front, with the CFS unit (if any) in view. For a Creality CFS,
take the unit straight on, so the four slots sit in one row; the anchors are placed left to right. Anchors are saved
with the picture and kept when you switch to another picture: **Your photo** stays in the list, and choosing it
again restores your placed slots.

A photo you have permission to share can be offered as a pull request following sections 2 to 7.
