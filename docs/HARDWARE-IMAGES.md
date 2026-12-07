# Printer and filament-unit pictures

The Live page shows each printer and filament unit (CFS, AMS, ACE, MMU, spool holder) with live data on top:
spool colour, remaining filament, the slot that is feeding, RFID tags and warnings. A printer's temperatures and
print progress are shown beside its picture, not on it.

## Where the picture comes from

For every printer and every unit Printport uses, in this order:

1. **Your own photo**, uploaded on this installation;
2. a **bundled photo** of the same model, if one with a redistributable licence exists (credited on the
   picture; see `services/printport/static/hardware/SOURCES.md`);
3. Printport's **illustration**, drawn from live data. It is always available.

Choose a different picture with the pencil button on the printer picture or **Use a photo / Picture** under a
filament unit: *Automatic*, *Illustration*, any bundled photo for that kind of device, *Your photo* or *Upload a photo…*.

Your own photo is kept for the device whatever you choose: switching to a bundled picture or to the illustration
does not remove it, and *Your photo* is listed again whenever you want it back, with its slots as you placed them.
*Automatic* shows your photo when you have one, otherwise a matching bundled photo, otherwise the illustration.

To remove your photo, open the device's picture dialog and choose **Remove your photo**. The file stays on this
installation. A device holds one place in the library (up to 64 devices with their own picture) while it has a picture
choice other than plain *Automatic*, or while it keeps a photo. Removing the photo frees that place, except for a device
with a bundled picture or the illustration: it keeps its place until it is set to *Automatic*. A device set to
*Automatic* keeps its place for as long as its photo stays attached.

## Your own photos

- JPEG, PNG, WebP, HEIC or HEIF (iPhone) up to 12 MB.
- Converted to JPEG at most 1600 pixels on the long side. **Location (GPS), camera data and all other metadata
  are removed** before the photo is stored.
- Stored only in this installation's data volume (included in backups) and shown only to people who can open
  this Printport. It is never sent to any other service or AI provider.

### Placing the slots

After uploading, click the centre of each slot on the photo in the order shown (slot 1, 2, …). Use *Marker size*
to match the spools and *Reset slot positions* to start again. Slots you do not place are listed under the
photo, so nothing is hidden. Slots are numbered in physical order (1A before 1B, A2 before A10). Placing is offered
only while the printer reports every slot of the unit and the unit has its full number of slots. If the slots shown
do not match the saved positions (a slot missing from the report, for example), the slots are listed under the photo
rather than drawn on a position that may belong to another slot. On a printer photo you may place the slots of the first filament unit (for example
an AMS or CFS on top of the printer).

## Bundled photos

Printport bundles only images whose licence allows redistribution: community photos under public domain,
CC0, CC BY or CC BY-SA licences, and manufacturer photos with the manufacturer's written permission or when the
manufacturer publishes them under an open licence itself: Creality's product images from its AGPL-3.0 slicer
Creality Print and Bambu Lab's from its AGPL-3.0 slicer Bambu Studio. The original files, their pinned source
commits and the conversion are kept in `tools/hardware-images`. A printer whose model has a bundled photo shows it
automatically, also a printer added before this release: a Creality K2 is told apart from a K2 Pro or K2 Plus by the
build volume it reports on every connection. Models without a suitably licensed photo (for example the Creality
CFS, the Prusa CORE One or Anycubic printers) keep the illustration. The
credit (author and licence) is shown with the photo and listed in `SOURCES.md`. Bundled images are separate works,
each under its own licence (also where that licence is the AGPL). Product names and logos are trademarks of their owners.

Contributions of suitable photos are welcome. The step-by-step guide, with the photo requirements, licences,
metadata removal and slot anchors, is [HARDWARE-IMAGE-CONTRIBUTION.md](HARDWARE-IMAGE-CONTRIBUTION.md); the rules
for each file are also at the end of `SOURCES.md`.
