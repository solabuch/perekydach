"""Ядро: очищення тексту й фото, елемент, черга, дедуп."""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import ExifTags, Image
from PIL.PngImagePlugin import PngInfo

from perekydach.core import MAX_BYTES, Clip, Item, Queue, QueueFull, Seen, TooBig, clean_image, clean_text


def _jpeg_with_exif() -> bytes:
    img = Image.new("RGB", (40, 20), (200, 30, 30))
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "TestPhone"
    exif[ExifTags.Base.Model] = "X-1000"
    exif[ExifTags.Base.Orientation] = 6  # повернути на 90°
    exif[ExifTags.IFD.GPSInfo] = {ExifTags.GPS.GPSLatitudeRef: "N", ExifTags.GPS.GPSLatitude: (50.0, 27.0, 0.0)}
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


class CleanTextTest(unittest.TestCase):
    def test_strips_invisible_keeps_zwj_and_newlines(self) -> None:
        raw = "При​віт\r\nсвіт﻿ ‮зло‬ 👨‍👩 \U000e0041"
        self.assertEqual(clean_text(raw), "Привіт\nсвіт зло 👨‍👩 ")


class CleanImageTest(unittest.TestCase):
    def test_jpeg_metadata_gone_rotation_applied(self) -> None:
        raw = _jpeg_with_exif()
        self.assertIn(b"TestPhone", raw)  # перевірка самого тесту: метадані справді були
        data, fmt = clean_image(raw)
        self.assertEqual(fmt, "jpeg")
        for marker in (b"TestPhone", b"X-1000", b"Exif"):
            self.assertNotIn(marker, data)
        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual(img.size, (20, 40))
            self.assertEqual(len(img.getexif()), 0)

    def test_png_text_chunks_gone(self) -> None:
        info = PngInfo()
        info.add_text("Author", "Справжнє Імʼя")
        buf = io.BytesIO()
        Image.new("RGBA", (8, 8), (0, 0, 0, 0)).save(buf, "PNG", pnginfo=info)
        data, fmt = clean_image(buf.getvalue())
        self.assertEqual(fmt, "png")
        with Image.open(io.BytesIO(data)) as img:
            self.assertNotIn("Author", img.info)
            self.assertEqual(img.mode, "RGBA")

    def test_palette_with_transparency_keeps_alpha(self) -> None:
        img = Image.new("P", (4, 4), 0)
        img.info["transparency"] = 0
        buf = io.BytesIO()
        img.save(buf, "GIF", transparency=0)
        data, fmt = clean_image(buf.getvalue())
        self.assertEqual(fmt, "png")
        with Image.open(io.BytesIO(data)) as out:
            self.assertEqual(out.mode, "RGBA")


class ItemTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        item = Item.from_clip("laptop", Clip("text", text="тест​"))
        self.assertEqual(item.text, "тест")
        again = Item.from_dict(item.to_dict())
        self.assertEqual(again, item)

    def test_rejects_bad(self) -> None:
        good = Item.from_clip("netbook", Clip("text", text="x")).to_dict()
        for key, value in (("id", "../../etc"), ("src", "phone"), ("kind", "file"), ("data", "@@@")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    Item.from_dict({**good, key: value})
        with self.assertRaises(ValueError):
            Item.from_clip("laptop", Clip("text", text=" ​ "))

    def test_too_big(self) -> None:
        with self.assertRaises(TooBig):
            Item.from_clip("laptop", Clip("text", text="я" * (MAX_BYTES // 2 + 1)))


class QueueTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_order_remove_persist_limit(self) -> None:
        q = Queue(self.dir / "q", limit=3)
        items = [Item.from_clip("laptop", Clip("text", text=f"№{i}")) for i in range(3)]
        for it in items:
            q.put(it)
        with self.assertRaises(QueueFull):
            q.put(Item.from_clip("laptop", Clip("text", text="зайвий")))
        self.assertEqual([i.id for i in q.items()], [i.id for i in items])
        removed = q.remove([items[1].id])
        self.assertEqual([i.id for i in removed], [items[1].id])
        again = Queue(self.dir / "q")  # після «перезапуску»
        self.assertEqual([i.id for i in again.items()], [items[0].id, items[2].id])
        self.assertEqual(len(again), 2)

    def test_broken_file_set_aside(self) -> None:
        q = Queue(self.dir / "q")
        (self.dir / "q" / "00000000000000000001-bad.json").write_text("{", encoding="utf-8")
        q.put(Item.from_clip("laptop", Clip("text", text="ок")))
        self.assertEqual(len(q.items()), 1)
        self.assertTrue((self.dir / "q" / "00000000000000000001-bad.bad").exists())

    def test_seen_persists_and_trims(self) -> None:
        s = Seen(self.dir / "seen.txt", limit=3)
        for i in range(5):
            s.add(f"{i:032x}")
        again = Seen(self.dir / "seen.txt", limit=3)
        self.assertNotIn(f"{0:032x}", again)
        self.assertIn(f"{4:032x}", again)


if __name__ == "__main__":
    unittest.main()
