"""Convert an original product image (tools/hardware-images/originals) into a bundled WebP.

    python tools/hardware-images/convert.py <original.png> <services/printport/static/hardware/...webp> [pad] [quality]

Steps: embedded ICC profile converted to sRGB; trimmed to the product (alpha > 8) plus `pad` pixels; pixels only, so
no EXIF, XMP or ICC data in the result; WebP at `quality`. Never upscales. Creality images used pad 8 / quality 90,
Bambu Lab images pad 6 / quality 92 (see sources.json for each file).
"""
import io
import sys

from PIL import Image, ImageCms


def convert(src: str, out: str, pad: int = 6, quality: int = 92) -> tuple[int, int]:
    im = Image.open(src)
    im.load()
    rgba = im.convert('RGBA')
    if 'icc_profile' in im.info:
        rgba = ImageCms.profileToProfile(rgba, ImageCms.ImageCmsProfile(io.BytesIO(im.info['icc_profile'])),
                                         ImageCms.createProfile('sRGB'), outputMode='RGBA')
    bb = rgba.getchannel('A').point(lambda v: 255 if v > 8 else 0).getbbox()
    bb = (max(bb[0] - pad, 0), max(bb[1] - pad, 0), min(bb[2] + pad, rgba.width), min(bb[3] + pad, rgba.height))
    crop = rgba.crop(bb)
    clean = Image.new('RGBA', crop.size)
    clean.putdata(list(crop.get_flattened_data()))
    clean.save(out, 'WEBP', quality=quality, method=6)
    return clean.size


if __name__ == '__main__':
    args = sys.argv[1:]
    print(convert(args[0], args[1], *(int(a) for a in args[2:4])))
