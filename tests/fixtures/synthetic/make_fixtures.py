"""Regenerate the synthetic spool-label fixtures (no real photographs, no recorded AI answers).

    python -m venv /tmp/fx && /tmp/fx/bin/pip install pillow pillow-heif
    /tmp/fx/bin/python tests/fixtures/synthetic/make_fixtures.py

spool-label.jpg: a drawn portrait "photo": grey spool, white label in the middle-left, blue filament window
below it, label text like a real filament box label. spool-label.heic: the same picture stored the way a phone
camera does (landscape sensor pixels, EXIF Orientation 6, Apple make/model tags and a dummy GPS block at 0,0) so
the import's rotation and metadata stripping are exercised. Encoding needs pillow-heif; Printport itself only
ships the decode-only pi-heif.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
W, H = 1440, 1920   # portrait, as viewed


def draw() -> Image.Image:
    im = Image.new('RGB', (W, H), (88, 92, 98))
    d = ImageDraw.Draw(im)
    d.ellipse((60, 260, W - 60, H - 260), fill=(40, 42, 46))                 # spool flange
    d.rectangle((int(W * .28), int(H * .38), int(W * .86), int(H * .56)), fill=(246, 246, 242))   # label
    d.rectangle((int(W * .36), int(H * .60), int(W * .84), int(H * .72)), fill=(20, 120, 230))    # filament window
    font = ImageFont.load_default(size=58)
    y = int(H * .40)
    for line in ('CREALITY', 'CR-PETG Technology Blue', '1.75mm 1.0kg', 'Print Temp:230-250°C', '9Z000000001'):
        d.text((int(W * .31), y), line, fill=(20, 20, 20), font=font)
        y += 70
    return im


def main() -> None:
    im = draw()
    im.save(HERE / 'spool-label.jpg', 'JPEG', quality=88)
    import pillow_heif
    sensor = im.resize((3024, 4032)).rotate(90, expand=True)                 # 4032 x 3024, needs Orientation 6
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = 'Apple'
    exif[0x0110] = 'iPhone (synthetic)'
    exif[0x8825] = {1: 'N', 2: (0.0, 0.0, 0.0), 3: 'E', 4: (0.0, 0.0, 0.0)}
    pillow_heif.from_pillow(sensor).save(HERE / 'spool-label.heic', quality=80, exif=exif.tobytes())


if __name__ == '__main__':
    main()
