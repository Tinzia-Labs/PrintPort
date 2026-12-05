"""Untrusted image intake: detect the format from the bytes, verify, bound, re-encode as JPEG.

JPEG, PNG, WebP, HEIC and HEIF are accepted. HEIC/HEIF (iPhone photos) are decoded with pi-heif, a decode-only
build of libheif/libde265 (LGPL-3; no encoder is shipped). libheif applies the HEIF rotation/mirror and pi-heif
resets the EXIF orientation, so exif_transpose never rotates twice. The re-encoded JPEG carries no EXIF, GPS,
XMP, ICC profile, depth map or thumbnail. The file name, extension and declared MIME type are never trusted."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

try:                                    # decode-only HEIC/HEIF support (amd64 and arm64 wheels)
    import pi_heif
    pi_heif.register_heif_opener()
    pi_heif.options.DECODE_THREADS = 1  # one HEVC decoder context: lower peak memory in a small container
    HEIF_AVAILABLE = True
except ImportError:                     # pragma: no cover - the image always ships it
    HEIF_AVAILABLE = False

import threading

# One decode at a time: a full-resolution phone photo needs tens of MB while it is being reduced, and the
# application runs in a memory-limited container. Uploads queue here instead of multiplying the peak.
_DECODE_LOCK = threading.Lock()

MAX_UPLOAD = 12 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_EDGE = 2048
ACCEPTED = {'JPEG', 'PNG', 'WEBP', 'HEIF'}
FORMAT_NAMES = {'JPEG': 'JPEG', 'PNG': 'PNG', 'WEBP': 'WebP', 'HEIF': 'HEIC/HEIF'}
SUPPORTED_TEXT = 'JPEG, PNG, WebP, HEIC or HEIF'
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
_HEIF_BRANDS = {b'heic', b'heix', b'heim', b'heis', b'hevc', b'hevx', b'mif1', b'msf1', b'mif2', b'avif'}


class ImageRejected(ValueError):
    """status: 413 too large, 415 not a supported image, 422 a supported format that could not be decoded."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def sniff(raw: bytes) -> str | None:
    """Format from the file's own bytes (magic numbers), independent of name and declared type."""
    head = raw[:32]
    if head.startswith(b'\xff\xd8\xff'):
        return 'JPEG'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'PNG'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'WEBP'
    if head[4:8] == b'ftyp':
        brands = {head[8:12]} | {head[i:i + 4] for i in range(16, min(len(head), 32), 4)}
        if brands & _HEIF_BRANDS:
            return 'AVIF' if head[8:12] == b'avif' else 'HEIF'
    return None


def describe(raw: bytes) -> dict:
    """Format and dimensions of an upload, for audit records (no pixels are decoded)."""
    fmt = sniff(raw)
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            return {'format': fmt or probe.format, 'width': probe.width, 'height': probe.height}
    except Exception:  # noqa: BLE001 - descriptive only
        return {'format': fmt}


def sanitize(raw: bytes, max_edge: int = MAX_EDGE) -> tuple[bytes, int, int]:
    """Return (jpeg_bytes, width, height). Raises ImageRejected (with an HTTP status) for anything unexpected."""
    if not raw:
        raise ImageRejected('The file is empty', 400)
    if len(raw) > MAX_UPLOAD:
        raise ImageRejected('Image must be at most 12 MB', 413)
    fmt = sniff(raw)
    if fmt is None or fmt == 'AVIF':
        raise ImageRejected(f'This file is not a {SUPPORTED_TEXT} image (the format is read from the file itself, '
                            'not its name)', 415)
    if fmt == 'HEIF' and not HEIF_AVAILABLE:  # pragma: no cover
        raise ImageRejected('HEIC/HEIF support is not installed on this server', 415)
    name = FORMAT_NAMES[fmt]
    with _DECODE_LOCK:
        return _sanitize(raw, fmt, name, max_edge)


def _heif_image(raw: bytes) -> Image.Image:
    """Primary HEIF image as a Pillow image sharing libheif's buffer (no second full-size copy). libheif has
    already applied the HEIF rotation/mirror, so the EXIF orientation is not applied again."""
    heif = pi_heif.open_heif(raw, convert_hdr_to_8bit=True)
    mode = heif.mode if heif.mode in ('RGB', 'RGBA') else None
    if mode is None:
        return heif.to_pillow()
    return Image.frombuffer(mode, heif.size, heif.data, 'raw', mode, heif.stride, 1)


def _sanitize(raw: bytes, fmt: str, name: str, max_edge: int) -> tuple[bytes, int, int]:
    try:
        with Image.open(io.BytesIO(raw), formats=[fmt]) as probe:
            if probe.width * probe.height > MAX_PIXELS:
                raise ImageRejected(f'The {name} image is {probe.width} × {probe.height} '
                                    f'({probe.width * probe.height / 1e6:.0f} MP); the limit is {MAX_PIXELS / 1e6:.0f} MP',
                                    413)
            probe.verify()
        if fmt == 'HEIF':
            img = _heif_image(raw)
            img.thumbnail((max_edge, max_edge), Image.LANCZOS)          # reduce first, then free the full frame
        else:
            img = Image.open(io.BytesIO(raw), formats=[fmt])
            if fmt == 'JPEG':
                img.draft('RGB', (max_edge, max_edge))                 # libjpeg scales while decoding (1/2, 1/4, 1/8)
            img.thumbnail((max_edge, max_edge), Image.LANCZOS)
            img = ImageOps.exif_transpose(img)                         # orientation on the small image, before metadata goes
        if img.mode not in ('RGB', 'L') or 'transparency' in img.info:     # incl. RGB/L PNGs with a transparent colour
            background = Image.new('RGB', img.size, (255, 255, 255))
            rgba = img.convert('RGBA')
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        elif img.mode == 'L':
            img = img.convert('RGB')
        img.info = {}                    # JPEG save reuses info (comment, ICC profile ...): nothing is carried over
        out = io.BytesIO()
        img.save(out, 'JPEG', quality=90, optimize=True)
        return out.getvalue(), img.width, img.height
    except ImageRejected:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageRejected(f'The {name} image has too many pixels (limit {MAX_PIXELS / 1e6:.0f} MP)', 413) from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, RuntimeError) as exc:
        raise ImageRejected(f'This {name} image could not be decoded; it may be damaged or use an unsupported '
                            f'variant ({type(exc).__name__})', 422) from exc


class UploadStore:
    """Content-addressed JPEG files under a dedicated directory."""

    def __init__(self, directory: str | os.PathLike):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, digest: str) -> Path:
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ImageRejected('Invalid image id')
        return self.dir / digest[:2] / f'{digest}.jpg'

    def save(self, jpeg: bytes) -> str:
        digest = hashlib.sha256(jpeg).hexdigest()
        target = self.path(digest)
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            tmp = target.with_suffix('.partial')
            tmp.write_bytes(jpeg)
            os.replace(tmp, target)
        return digest

    def read(self, digest: str) -> bytes | None:
        target = self.path(digest)
        return target.read_bytes() if target.exists() else None

    def delete(self, digest: str) -> None:
        self.path(digest).unlink(missing_ok=True)
