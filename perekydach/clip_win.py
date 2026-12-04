"""Буфер обміну Windows: текст – CF_UNICODETEXT, фото – CF_DIB + формат «PNG» (ctypes, без pywin32)."""
from __future__ import annotations

import ctypes
import io
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageGrab

from .core import IMAGE_EXT, Clip

log = logging.getLogger(__name__)

CF_UNICODETEXT = 13
CF_DIB = 8
GMEM_MOVEABLE = 0x0002

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
_user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL

_CF_PNG = _user32.RegisterClipboardFormatW("PNG")  # з прозорістю – для браузерів, Office, Paint.NET


@contextmanager
def _opened() -> Iterator[None]:
    for _ in range(20):  # буфер може саме тримати інша програма – пробуємо ~1 с
        if _user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise OSError("буфер обміну зайнятий іншою програмою")
    try:
        yield
    finally:
        _user32.CloseClipboard()


def _put(fmt: int, data: bytes) -> None:
    handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    ptr = _kernel32.GlobalLock(handle)
    ctypes.memmove(ptr, data, len(data))
    _kernel32.GlobalUnlock(handle)
    if not _user32.SetClipboardData(fmt, handle):  # успіх – пам'ять тепер належить буферу
        _kernel32.GlobalFree(handle)
        raise ctypes.WinError(ctypes.get_last_error())


def _get_text() -> str | None:
    with _opened():
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)


def read_clipboard() -> Clip | None:
    """Текст, якщо є; інакше картинка (з буфера або скопійований у Провіднику файл-картинка)."""
    text = _get_text()
    if text and text.strip():
        return Clip("text", text=text.replace("\r\n", "\n"))
    got = ImageGrab.grabclipboard()
    if isinstance(got, Image.Image):
        buf = io.BytesIO()
        got.save(buf, "PNG")
        return Clip("image", image=buf.getvalue())
    if isinstance(got, list):
        for name in got:
            path = Path(name)
            if path.suffix.lower() in IMAGE_EXT and path.is_file():
                return Clip("image", image=path.read_bytes())
    return None


def write_text(text: str) -> None:
    data = (text.replace("\n", "\r\n") + "\0").encode("utf-16-le")
    with _opened():
        _user32.EmptyClipboard()
        _put(CF_UNICODETEXT, data)


def write_image(data: bytes) -> None:
    with Image.open(io.BytesIO(data)) as img:
        img.load()
        png = io.BytesIO()
        img.save(png, "PNG")
        bmp = io.BytesIO()
        img.convert("RGB").save(bmp, "BMP")
    with _opened():
        _user32.EmptyClipboard()
        _put(CF_DIB, bmp.getvalue()[14:])  # BMP без 14-байтного заголовка файлу = DIB
        _put(_CF_PNG, png.getvalue())
