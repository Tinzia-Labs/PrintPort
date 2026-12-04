# Printer and filament-unit pictures

The Live page shows each printer and filament unit (CFS, AMS, ACE, MMU, spool holder) with live data on top:
spool colour, remaining filament, the slot that is feeding, RFID tags, warnings, and for printers the nozzle
temperature and print progress.

## Where the picture comes from

For every printer and every unit Printport uses, in this order:

1. **Your own photo**, uploaded on this installation;
2. a **bundled photo** of the same model, if one with a redistributable licence exists (credited on the
   picture; see `services/printport/static/hardware/SOURCES.md`);
3. Printport's **illustration**, drawn from live data. It is always available.

Choose a different picture with the pencil button on the printer picture or **Use a photo / Picture** under a
filament unit: *Automatic*, *Illustration*, any bundled photo for that kind of device, or *Upload a photo…*.

## Your own photos

- JPEG, PNG, WebP, HEIC or HEIF (iPhone) up to 12 MB.
- Converted to JPEG at most 1600 pixels on the long side. **Location (GPS), camera data and all other metadata
  are removed** before the photo is stored.
- Stored only in this installation's data volume (included in backups) and shown only to people who can open
  this Printport. It is never sent to any other service or AI provider.

### Placing the slots

After uploading, click the centre of each slot on the photo in the order shown (slot 1, 2, …). Use *Marker size*
to match the spools and *Reset slot positions* to start again. Slots you do not place are listed under the
photo, so nothing is hidden. On a printer photo you may place the slots of the first filament unit (for example
an AMS or CFS on top of the printer).

## Bundled photos

Printport bundles only images whose licence allows redistribution: community photos under public domain,
CC0, CC BY or CC BY-SA licences, and manufacturer photos only with the manufacturer's written permission. The
credit (author and licence) is shown with the photo and listed in `SOURCES.md`. Bundled images are separate works;
the AGPL licence of Printport does not apply to them. Product names and logos are trademarks of their owners.

Contributions of suitable photos are welcome: see the rules at the end of `SOURCES.md` (no people, no serial
numbers or network names, no metadata, a licence from the allow-list).
