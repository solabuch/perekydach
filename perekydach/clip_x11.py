"""Буфер обміну X11 через xclip: текст – UTF8_STRING, фото – image/png; файл-картинка з файлового менеджера – text/uri-list."""
from __future__ import annotations

import io
import logging
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image

from .core import IMAGE_EXT, Clip

log = logging.getLogger(__name__)

_SEL = ["xclip", "-selection", "clipboard"]
_TEXT_TARGETS = ("UTF8_STRING", "text/plain;charset=utf-8", "STRING", "TEXT", "text/plain")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _out(target: str) -> bytes:
    return subprocess.run([*_SEL, "-t", target, "-o"], capture_output=True, timeout=5, check=True).stdout


def _in(data: bytes, *target: str) -> None:
    # xclip читає все з stdin і йде у фон тримати буфер; stdout/stderr не перехоплювати, бо run() чекав би на фоновий процес
    subprocess.run(
        [*_SEL, *target, "-i"], input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=True
    )


def read_clipboard() -> Clip | None:
    """Файл-картинка, інакше текст, інакше картинка."""
    try:
        targets = _out("TARGETS").decode(errors="replace").split()
    except (OSError, subprocess.SubprocessError):
        return None  # буфер порожній
    try:
        if "text/uri-list" in targets:
            for line in _out("text/uri-list").decode(errors="replace").splitlines():
                url = urlsplit(line.strip())
                if url.scheme == "file":
                    path = Path(unquote(url.path))
                    if path.suffix.lower() in IMAGE_EXT and path.is_file():
                        return Clip("image", image=path.read_bytes())
        for target in _TEXT_TARGETS:
            if target in targets:
                text = _out(target).decode("utf-8", errors="replace")
                if text.strip():
                    return Clip("text", text=text)
                break
        images = [t for t in targets if t.startswith("image/")]
        if images:
            return Clip("image", image=_out("image/png" if "image/png" in images else images[0]))
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("буфер не прочитався: %s", e)
    return None


def write_text(text: str) -> None:
    _in(text.encode("utf-8"))


def write_image(data: bytes) -> None:
    if not data.startswith(_PNG_MAGIC):  # JPEG тощо – у PNG: його вставлять усі програми
        with Image.open(io.BytesIO(data)) as img:
            buf = io.BytesIO()
            img.save(buf, "PNG")
        data = buf.getvalue()
    _in(data, "-t", "image/png")
