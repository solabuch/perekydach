"""Ядро Перекидача: елемент передачі, очищення тексту й фото, черга на диску, пам'ять отриманих id."""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

log = logging.getLogger(__name__)

# без цього заголовка хаб відповідає 403: сторінка в браузері не додасть свій заголовок без дозволу CORS
HEADER = "X-Perekydach"
MAX_BYTES = 20 * 1024 * 1024  # ліміт одного елемента
SOURCES = ("laptop", "netbook")
IMAGE_EXT = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"})

# невидимі символи, якими сайти можуть мітити скопійований текст; ZWJ (U+200D) лишаємо – на ньому складені емодзі
_INVISIBLE = re.compile(
    "[​‌‎‏⁠-⁤﻿‪-‮⁦-⁩\U000e0000-\U000e007f]"
)
_ID = re.compile(r"[0-9a-f]{32}")


class TooBig(ValueError):
    """Елемент більший за MAX_BYTES."""


class QueueFull(RuntimeError):
    """У черзі вже ліміт елементів."""


@dataclass(frozen=True)
class Clip:
    """Те, що взяли з буфера чи вставили у віконце, ще до очищення."""

    kind: str  # "text" | "image"
    text: str = ""
    image: bytes = b""


def clean_text(text: str) -> str:
    """Простий текст: переноси рядків – \\n, без невидимих символів-міток."""
    return _INVISIBLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def clean_image(raw: bytes) -> tuple[bytes, str]:
    """Перекодовує картинку без метаданих: EXIF (GPS, камера), ICC, текстові чанки.

    Поворот з EXIF застосовується до самих пікселів. JPEG лишається JPEG (щоб фото не роздувались у PNG),
    решта – PNG. Повертає (байти, "png" | "jpeg").
    """
    with Image.open(io.BytesIO(raw)) as src:
        fmt = "jpeg" if src.format == "JPEG" else "png"
        try:
            img = ImageOps.exif_transpose(src)
        except Exception:  # noqa: BLE001 – зіпсований EXIF: беремо пікселі як є
            log.warning("EXIF не прочитався, поворот пропущено")
            img = src.copy()
    if fmt == "jpeg":
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
    elif img.mode not in ("RGB", "RGBA", "L", "LA"):
        img = img.convert("RGBA" if img.has_transparency_data else "RGB")
    img.info.clear()  # звідси Pillow бере ICC, EXIF, dpi і текст при збереженні
    out = io.BytesIO()
    if fmt == "jpeg":
        img.save(out, "JPEG", quality=92)
    else:
        img.save(out, "PNG")
    return out.getvalue(), fmt


@dataclass(frozen=True)
class Item:
    """Одна передача: текст (UTF-8) або фото (PNG/JPEG без метаданих)."""

    id: str
    kind: str  # "text" | "image"
    src: str  # "laptop" | "netbook"
    ts: float
    data: bytes
    fmt: str = ""  # для фото: "png" | "jpeg"

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.id):
            raise ValueError("поганий id")
        if self.src not in SOURCES:
            raise ValueError(f"невідоме джерело {self.src!r}")
        if self.kind == "text":
            if self.fmt:
                raise ValueError("у тексту нема формату")
        elif self.kind == "image":
            if self.fmt not in ("png", "jpeg"):
                raise ValueError(f"невідомий формат фото {self.fmt!r}")
        else:
            raise ValueError(f"невідомий тип {self.kind!r}")
        if not self.data:
            raise ValueError("порожньо")
        if len(self.data) > MAX_BYTES:
            raise TooBig(f"{len(self.data) / 2**20:.1f} МБ, ліміт {MAX_BYTES // 2**20} МБ")

    @classmethod
    def from_clip(cls, src: str, clip: Clip) -> Item:
        """Новий елемент з очищеного вмісту."""
        if clip.kind == "text":
            text = clean_text(clip.text)
            if not text.strip():
                raise ValueError("порожній текст")
            return cls(uuid.uuid4().hex, "text", src, time.time(), text.encode("utf-8"))
        if clip.kind == "image":
            if len(clip.image) > 8 * MAX_BYTES:  # гігантів навіть не розпаковуємо
                raise TooBig(f"файл {len(clip.image) / 2**20:.0f} МБ – завеликий")
            data, fmt = clean_image(clip.image)
            return cls(uuid.uuid4().hex, "image", src, time.time(), data, fmt)
        raise ValueError(f"невідомий тип {clip.kind!r}")

    @property
    def text(self) -> str:
        return self.data.decode("utf-8")

    @property
    def ext(self) -> str:
        return "jpg" if self.fmt == "jpeg" else "png"

    def describe(self) -> str:
        """Для логів: без вмісту, лише id, тип і розмір."""
        kind = f"image/{self.fmt}" if self.kind == "image" else "text"
        return f"{self.id[:8]} {kind} {len(self.data)} Б"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "src": self.src,
            "ts": self.ts,
            "fmt": self.fmt,
            "data": base64.b64encode(self.data).decode("ascii"),
        }

    @classmethod
    def from_dict(cls, d: object) -> Item:
        if not isinstance(d, dict):
            raise ValueError("очікував об'єкт")
        try:
            data = base64.b64decode(d["data"], validate=True)
            return cls(str(d["id"]), str(d["kind"]), str(d["src"]), float(d["ts"]), data, str(d.get("fmt", "")))
        except (KeyError, TypeError) as e:
            raise ValueError(f"поганий елемент: {e}") from e


class Queue:
    """Черга в теці: кожен елемент – окремий JSON, запис атомарний (tmp → replace), порядок – за часом постановки."""

    def __init__(self, folder: Path, limit: int = 50) -> None:
        self.folder = folder
        self.limit = limit
        self._lock = threading.Lock()
        folder.mkdir(parents=True, exist_ok=True)

    def _files(self) -> list[Path]:
        return sorted(self.folder.glob("*.json"))

    def __len__(self) -> int:
        with self._lock:
            return len(self._files())

    def put(self, item: Item) -> None:
        with self._lock:
            if len(self._files()) >= self.limit:
                raise QueueFull(f"у черзі вже {self.limit}")
            path = self.folder / f"{time.time_ns():020d}-{item.id}.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(item.to_dict()), encoding="utf-8")
            os.replace(tmp, path)

    def _read(self, path: Path) -> Item | None:
        try:
            return Item.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            log.error("зіпсований елемент черги %s: %s – відкладаю вбік (.bad)", path.name, e)
            path.replace(path.with_suffix(".bad"))
            return None

    def items(self, limit: int | None = None) -> list[Item]:
        """Найстаріші елементи (не більше limit)."""
        out: list[Item] = []
        with self._lock:
            for path in self._files():
                if limit is not None and len(out) >= limit:
                    break
                item = self._read(path)
                if item is not None:
                    out.append(item)
        return out

    def remove(self, ids: Iterable[str]) -> list[Item]:
        """Прибирає доставлені; повертає, що прибрано."""
        wanted = set(ids)
        removed: list[Item] = []
        with self._lock:
            for path in self._files():
                if path.stem.split("-", 1)[-1] not in wanted:
                    continue
                item = self._read(path)
                if item is not None:
                    removed.append(item)
                path.unlink(missing_ok=True)
        return removed


class Seen:
    """Id уже отриманих елементів – щоб повтор після втраченого ack не показався двічі. Зберігається у файлі."""

    def __init__(self, path: Path, limit: int = 300) -> None:
        self.path = path
        self.limit = limit
        self._lock = threading.Lock()
        try:
            ids = path.read_text(encoding="ascii").split()
        except OSError:
            ids = []
        self._ids: deque[str] = deque(ids[-limit:], maxlen=limit)
        self._set = set(self._ids)

    def __contains__(self, item_id: object) -> bool:
        with self._lock:
            return item_id in self._set

    def add(self, item_id: str) -> None:
        with self._lock:
            if item_id in self._set:
                return
            if len(self._ids) == self.limit:
                self._set.discard(self._ids[0])
            self._ids.append(item_id)
            self._set.add(item_id)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text("\n".join(self._ids) + "\n", encoding="ascii")
            os.replace(tmp, self.path)
