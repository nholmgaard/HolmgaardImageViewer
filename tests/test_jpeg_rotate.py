"""Lossless rotation: the compressed data must stay identical."""

import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import piexif
from PIL import Image, ImageOps

from src import jpeg_rotate
from src.jpeg_rotate import RotateError


def _scan_data(data: bytes) -> bytes:
    """Everything from the start-of-scan marker on: the compressed image."""
    i = 2
    while data[i] == 0xFF and data[i + 1] != 0xDA:
        i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return data[i:]


def _jpeg(size=(37, 23), exif: dict | None = None) -> bytes:
    img = Image.new("RGB", size)
    for x in range(size[0]):
        for y in range(size[1]):
            img.putpixel((x, y), (x * 6 % 256, y * 11 % 256, (x * y) % 256))
    out = io.BytesIO()
    kwargs = {"exif": piexif.dump(exif)} if exif is not None else {}
    img.save(out, "JPEG", quality=90, **kwargs)
    return out.getvalue()


def _shown(path: Path) -> Image.Image:
    return ImageOps.exif_transpose(Image.open(path)).convert("RGB")


class RotateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _file(self, data: bytes, name: str = "a.jpg") -> Path:
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_tag_present_changes_only_two_bytes(self):
        for order_exif in ({"0th": {piexif.ImageIFD.Orientation: 1}},):
            path = self._file(_jpeg(exif=order_exif))
            before = path.read_bytes()
            mtime = path.stat().st_mtime_ns
            self.assertEqual(jpeg_rotate.rotate(path, True), (1, 6))
            after = path.read_bytes()
            self.assertEqual(len(before), len(after))
            self.assertEqual(sum(a != b for a, b in zip(before, after)), 1)
            self.assertEqual(path.stat().st_mtime_ns, mtime)

    def test_four_turns_restore_the_file_for_every_orientation(self):
        for start in range(1, 9):
            for clockwise in (True, False):
                path = self._file(_jpeg(exif={"0th": {piexif.ImageIFD.Orientation: start}}))
                original = path.read_bytes()
                for _ in range(4):
                    jpeg_rotate.rotate(path, clockwise)
                self.assertEqual(path.read_bytes(), original, (start, clockwise))

    def test_displayed_picture_turns_the_right_way(self):
        for start in range(1, 9):
            path = self._file(_jpeg(exif={"0th": {piexif.ImageIFD.Orientation: start}}))
            shown = _shown(path)
            jpeg_rotate.rotate(path, True)
            self.assertEqual(_shown(path).tobytes(),
                             shown.transpose(Image.Transpose.ROTATE_270).tobytes(), start)
            jpeg_rotate.rotate(path, False)
            self.assertEqual(_shown(path).tobytes(), shown.tobytes(), start)
            jpeg_rotate.rotate(path, False)
            self.assertEqual(_shown(path).tobytes(),
                             shown.transpose(Image.Transpose.ROTATE_90).tobytes(), start)

    def test_big_endian_exif(self):
        # piexif writes big-endian ("MM") blocks
        path = self._file(_jpeg(exif={"0th": {piexif.ImageIFD.Orientation: 3}}))
        self.assertEqual(jpeg_rotate.rotate(path, True), (3, 8))
        self.assertEqual(piexif.load(str(path))["0th"][piexif.ImageIFD.Orientation], 8)

    def test_no_exif_gets_a_minimal_block_and_pixels_are_untouched(self):
        path = self._file(_jpeg())
        scan = _scan_data(path.read_bytes())
        self.assertEqual(jpeg_rotate.rotate(path, True), (1, 6))
        self.assertEqual(_scan_data(path.read_bytes()), scan)
        self.assertEqual(piexif.load(str(path))["0th"][piexif.ImageIFD.Orientation], 6)
        for _ in range(3):
            jpeg_rotate.rotate(path, True)
        self.assertEqual(_shown(path).tobytes(), _shown(self._file(_jpeg(), "b.jpg")).tobytes())
        self.assertEqual(_scan_data(path.read_bytes()), scan)
        self.assertEqual(list(self.dir.glob(".rotate-*")), [])

    def test_exif_without_orientation_keeps_other_tags(self):
        exif = {"0th": {piexif.ImageIFD.Make: b"Camera"},
                "Exif": {piexif.ExifIFD.DateTimeOriginal: b"2020:01:02 03:04:05"}}
        path = self._file(_jpeg(exif=exif))
        scan = _scan_data(path.read_bytes())
        self.assertEqual(jpeg_rotate.rotate(path, False), (1, 8))
        loaded = piexif.load(str(path))
        self.assertEqual(loaded["0th"][piexif.ImageIFD.Make], b"Camera")
        self.assertEqual(loaded["Exif"][piexif.ExifIFD.DateTimeOriginal], b"2020:01:02 03:04:05")
        self.assertEqual(_scan_data(path.read_bytes()), scan)
        self.assertEqual(sum(1 for _ in self.dir.iterdir()), 1)

    def test_maker_note_without_orientation_is_refused(self):
        exif = {"Exif": {piexif.ExifIFD.MakerNote: b"\x01\x02\x03\x04"}}
        path = self._file(_jpeg(exif=exif))
        before = path.read_bytes()
        with self.assertRaises(RotateError):
            jpeg_rotate.rotate(path, True)
        self.assertEqual(path.read_bytes(), before)

    def test_not_a_jpeg(self):
        png = self._file(b"\x89PNG....", "a.png")
        with self.assertRaises(RotateError):
            jpeg_rotate.rotate(png, True)
        fake = self._file(b"not a jpeg", "b.jpg")
        with self.assertRaises(RotateError):
            jpeg_rotate.rotate(fake, True)
        self.assertEqual(fake.read_bytes(), b"not a jpeg")


if __name__ == "__main__":
    unittest.main()
