"""Lossless JPEG rotation by changing the EXIF Orientation tag.

The compressed image data is never touched, so nothing is lost and a rotation
can be undone exactly.  The viewer (and most other programs) show the image
turned according to the tag.

* File has an Orientation tag (every camera writes one): its two bytes are
  overwritten in place; the rest of the file is byte for byte identical.
* File has no EXIF at all (typically scans): a minimal EXIF segment holding
  only the tag is inserted.
* File has EXIF but no Orientation tag: the EXIF block is rewritten with the
  tag added — unless it holds a maker note, whose internal offsets would break.
"""

from __future__ import annotations

import os
import struct
import tempfile
from pathlib import Path

import piexif

JPEG_SUFFIXES = frozenset({".jpg", ".jpeg"})

_ORIENTATION_TAG = 0x0112
_EXIF_IFD_TAG    = 0x8769
_MAKER_NOTE_TAG  = 0x927C
_EXIF_HEADER     = b"Exif\x00\x00"

# Orientation after turning the displayed image a quarter turn.
_CLOCKWISE        = {1: 6, 2: 7, 3: 8, 4: 5, 5: 2, 6: 3, 7: 4, 8: 1}
_COUNTERCLOCKWISE = {1: 8, 2: 5, 3: 6, 4: 7, 5: 4, 6: 1, 7: 2, 8: 3}


class RotateError(Exception):
    """The file cannot be rotated; it has not been changed."""


def is_rotatable(path: Path) -> bool:
    return path.suffix.lower() in JPEG_SUFFIXES


def rotate(path: Path, clockwise: bool) -> tuple[int, int]:
    """Turn *path* a quarter turn; returns (old, new) EXIF orientation."""
    if not is_rotatable(path):
        raise RotateError("Lossless rotation works for JPEG files only")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RotateError(f"Cannot read {path.name}: {exc}") from exc
    if data[:2] != b"\xff\xd8":
        raise RotateError(f"{path.name} is not a JPEG file")

    exif = _find_exif(data)
    old = 1
    if exif is not None and exif.orientation_offset is not None:
        old = exif.orientation
    if old not in _CLOCKWISE:
        raise RotateError(f"Unknown EXIF orientation {old}")
    new = (_CLOCKWISE if clockwise else _COUNTERCLOCKWISE)[old]

    if exif is not None and exif.orientation_offset is not None:
        _patch_in_place(path, exif.orientation_offset, exif.byte_order, new)
    else:
        _write_with_new_exif(path, data, exif, new)
    return old, new


# ── reading ──────────────────────────────────────────────────────────────────

class _Exif:
    """Where the orientation tag sits in the file."""

    def __init__(self, byte_order: str, orientation: int,
                 orientation_offset: int | None, has_maker_note: bool) -> None:
        self.byte_order = byte_order                 # struct prefix: "<" or ">"
        self.orientation = orientation
        self.orientation_offset = orientation_offset  # absolute, of the 2-byte value
        self.has_maker_note = has_maker_note


def _find_exif(data: bytes) -> _Exif | None:
    """Locate the EXIF segment and its orientation tag, or None without EXIF."""
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                 # fill byte
            i += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker in (0xD9, 0xDA):         # end of image / start of scan
            return None
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        body = i + 4
        if marker == 0xE1 and data[body:body + 6] == _EXIF_HEADER:
            return _parse_tiff(data, body + 6, body + length - 2)
        i += 2 + length
    return None


def _parse_tiff(data: bytes, tiff: int, end: int) -> _Exif | None:
    """Parse the TIFF block of an EXIF segment (IFD0 and the Exif sub-IFD)."""
    order = {b"II": "<", b"MM": ">"}.get(data[tiff:tiff + 2])
    if order is None:
        return None

    def u16(at: int) -> int:
        return struct.unpack(order + "H", data[at:at + 2])[0]

    def u32(at: int) -> int:
        return struct.unpack(order + "I", data[at:at + 4])[0]

    def entries(ifd: int):
        at = tiff + ifd
        if at + 2 > end:
            return
        for k in range(u16(at)):
            e = at + 2 + 12 * k
            if e + 12 > end:
                return
            yield e, u16(e)

    try:
        orientation, offset, exif_ifd = 1, None, None
        for e, tag in entries(u32(tiff + 4)):
            if tag == _ORIENTATION_TAG and u16(e + 2) == 3 and u32(e + 4) == 1:
                orientation, offset = u16(e + 8), e + 8
            elif tag == _EXIF_IFD_TAG:
                exif_ifd = u32(e + 8)
        has_maker_note = exif_ifd is not None and any(
            tag == _MAKER_NOTE_TAG for _e, tag in entries(exif_ifd))
    except struct.error:
        return None
    return _Exif(order, orientation, offset, has_maker_note)


# ── writing ──────────────────────────────────────────────────────────────────

def _patch_in_place(path: Path, offset: int, order: str, value: int) -> None:
    """Overwrite the two bytes of the orientation value, keeping file times."""
    try:
        stat = path.stat()
        with path.open("r+b") as fh:
            fh.seek(offset)
            fh.write(struct.pack(order + "H", value))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    except OSError as exc:
        raise RotateError(f"Cannot write {path.name}: {exc}") from exc


def _write_with_new_exif(path: Path, data: bytes, exif: _Exif | None,
                         orientation: int) -> None:
    """Insert (or complete) the EXIF block so it carries *orientation*."""
    if exif is None:
        exif_dict = {"0th": {piexif.ImageIFD.Orientation: orientation}}
    else:
        if exif.has_maker_note:
            raise RotateError(
                f"{path.name} has EXIF with a maker note but no orientation "
                "tag; left unchanged")
        try:
            exif_dict = piexif.load(data)
            exif_dict["0th"][piexif.ImageIFD.Orientation] = orientation
        except Exception as exc:
            raise RotateError(f"Cannot read the EXIF of {path.name}: {exc}") from exc
    try:
        exif_bytes = piexif.dump(exif_dict)   # insert() replaces an old EXIF segment
        stat = path.stat()
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".rotate-",
                                        suffix=".tmp")
        os.close(fd)
        try:
            piexif.insert(exif_bytes, data, tmp_name)
            os.chmod(tmp_name, stat.st_mode & 0o7777)
            os.utime(tmp_name, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
    except RotateError:
        raise
    except Exception as exc:
        raise RotateError(f"Cannot write {path.name}: {exc}") from exc

