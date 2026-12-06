# Bundled hardware images: sources and licences

These images are separate works bundled with Printport. They are **not** covered by Printport's AGPL licence;
each keeps its own licence below. Printport shows the credit next to the image wherever it is displayed.

| File | Shows | Author | Licence | Source | Changes |
|------|-------|--------|---------|--------|---------|
| `community/bambu-x1c-ams.webp` | Bambu Lab X1 Carbon with AMS | Benlisquare | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Bambu_Lab_X1_Carbon_with_AMS_module.jpg) | cropped, background removed, resized; the adapted image is licensed CC BY-SA 4.0 |
| `community/creality-k1c.webp` | Creality K1C | Mortymore | [CC BY 2.0](https://creativecommons.org/licenses/by/2.0/) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Creality-K1C.jpg) | cropped, background removed, resized |
| `community/prusa-mk4.webp` | Original Prusa MK4 | Majkluss | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Prusa_MK4.jpg) | cropped, background removed, resized; the adapted image is licensed CC BY-SA 4.0 |
| `community/bambu-ams.webp` | Bambu Lab AMS (four-spool unit), cropped from the X1 Carbon with AMS photo | Benlisquare | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Bambu_Lab_X1_Carbon_with_AMS_module.jpg) | cropped to the AMS module, resized, metadata removed; the adapted image is licensed CC BY-SA 4.0 |
| `community/voron-2-4.webp` | Voron 2.4 printer | disinterpreter | [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0/) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Voron_3D_printer.jpg) | resized, metadata removed; the adapted image is licensed CC BY-SA 2.0 |
| `manufacturer/creality-k2-plus.webp` | Creality K2 Plus | Creality | [AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.html), as published by Creality | [Creality Print `Creality K2 Plus_cover.png`](https://github.com/CrealityOfficial/CrealityPrint/blob/eda82ef85191031f8ac3b6c420b660460ecd7d41/resources/profiles/Creality/Creality%20K2%20Plus_cover.png) | colour converted to sRGB, trimmed to the product, saved as WebP without metadata |
| `manufacturer/creality-k2-pro.webp` | Creality K2 Pro | Creality | [AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.html), as published by Creality | [Creality Print `Creality K2 Pro_cover.png`](https://github.com/CrealityOfficial/CrealityPrint/blob/eda82ef85191031f8ac3b6c420b660460ecd7d41/resources/profiles/Creality/Creality%20K2%20Pro_cover.png) | colour converted to sRGB, trimmed to the product, saved as WebP without metadata |
| `manufacturer/creality-k2.webp` | Creality K2 | Creality | [AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.html), as published by Creality | [Creality Print `Creality K2_cover.png`](https://github.com/CrealityOfficial/CrealityPrint/blob/eda82ef85191031f8ac3b6c420b660460ecd7d41/resources/profiles/Creality/Creality%20K2_cover.png) | colour converted to sRGB, trimmed to the product, saved as WebP without metadata |
| `manufacturer/creality-k1-max.webp` | Creality K1 Max | Creality | [AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.html), as published by Creality | [Creality Print `Creality K1 Max_cover.png`](https://github.com/CrealityOfficial/CrealityPrint/blob/eda82ef85191031f8ac3b6c420b660460ecd7d41/resources/profiles/Creality/Creality%20K1%20Max_cover.png) | colour converted to sRGB, trimmed to the product, saved as WebP without metadata |
| `manufacturer/creality-k1.webp` | Creality K1 | Creality | [AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.html), as published by Creality | [Creality Print `Creality K1_cover.png`](https://github.com/CrealityOfficial/CrealityPrint/blob/eda82ef85191031f8ac3b6c420b660460ecd7d41/resources/profiles/Creality/Creality%20K1_cover.png) | colour converted to sRGB, trimmed to the product, saved as WebP without metadata |
| `manufacturer/creality-ender-3-v3.webp` | Creality Ender-3 V3 | Creality | [AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.html), as published by Creality | [Creality Print `Creality Ender-3 V3_cover.png`](https://github.com/CrealityOfficial/CrealityPrint/blob/eda82ef85191031f8ac3b6c420b660460ecd7d41/resources/profiles/Creality/Creality%20Ender-3%20V3_cover.png) | colour converted to sRGB, trimmed to the product, saved as WebP without metadata |

Product names and logos visible in the photographs are trademarks of their owners. Their appearance does not imply
endorsement of Printport. Manufacturer photos are added only with written permission that allows redistribution in
this open-source project (recorded here with the permission reference), or when the manufacturer itself publishes the
image under an open licence. The `manufacturer/creality-*` images are Creality's own product images from its
open-source slicer Creality Print, which Creality publishes under the GNU AGPL-3.0 (`LICENSE.txt` in that
repository; no separate terms for its images). They are redistributed here under the same licence, with the source
file and commit linked above.

Rules for adding an image (enforced in review and by `tests/test_hardware_images.py`):

- a licence from the allow-list in `services/printport/api_hardware.py` (CC0, public domain, CC BY, CC BY-SA,
  documented manufacturer permission, or the manufacturer's own AGPL-3.0 publication); no "non-commercial" or "no derivatives" licences;
- no people, faces, reflections of people, serial numbers, network names or other personal data in the picture;
- pixels only: no EXIF, XMP or ICC metadata in the file;
- an entry in `catalog.json` with author, licence, source and changes, and a row in this table.

Users' own photos are uploaded on their installation, stored only in its data volume, re-encoded without
metadata, and never bundled, published or sent anywhere.
