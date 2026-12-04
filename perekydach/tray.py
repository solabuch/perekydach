"""Значок у треї (pystray): малюється Pillow; зелений – інший пристрій на зв'язку, сірий – ні."""
from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Callable

from PIL import Image, ImageDraw

if sys.platform != "win32":
    os.environ.setdefault("PYSTRAY_BACKEND", "xorg")  # трей polybar – XEmbed, а Gtk на нетбуці нема

import pystray  # noqa: E402 – після вибору backend

log = logging.getLogger(__name__)

ONLINE = (63, 185, 80, 255)
OFFLINE = (139, 148, 158, 255)
WHITE = (255, 255, 255, 255)


def draw_icon(online: bool, size: int = 64) -> Image.Image:
    """Кругляста плашка з двома стрілками ⇄."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((1, 1, size - 2, size - 2), radius=size // 4, fill=ONLINE if online else OFFLINE)
    w = max(2, size // 12)
    head = size * 0.14
    x0, x1 = size * 0.2, size * 0.8
    y1, y2 = size * 0.36, size * 0.64
    d.line((x0, y1, x1 - head / 2, y1), fill=WHITE, width=w)
    d.polygon([(x1, y1), (x1 - head, y1 - head), (x1 - head, y1 + head)], fill=WHITE)
    d.line((x0 + head / 2, y2, x1, y2), fill=WHITE, width=w)
    d.polygon([(x0, y2), (x0 + head, y2 - head), (x0 + head, y2 + head)], fill=WHITE)
    return img


class Tray:
    """Ноут: лівий клік – віконце, правий – меню. Нетбук (xorg): меню нема, клік – віконце."""

    def __init__(
        self,
        title: str,
        on_open: Callable[[], None],
        on_restart: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Відкрити", lambda icon, item: on_open(), default=True),
            pystray.MenuItem("Перезапустити", lambda icon, item: on_restart()),
            pystray.MenuItem("Вийти", lambda icon, item: on_quit()),
        )
        # xorg-backend пише назву у WM_NAME як latin-1 – кирилиця його валить, а підказок при наведенні там однаково нема
        self._titles = sys.platform == "win32"
        self._online = False
        self._tooltip = title
        self.icon = pystray.Icon("perekydach", draw_icon(False), title if self._titles else "Perekydach", menu)

    def start(self) -> None:
        threading.Thread(target=self.icon.run, name="tray", daemon=True).start()

    def set_state(self, online: bool, tooltip: str) -> None:
        self._online = online
        self._tooltip = tooltip[:120]
        self.icon.icon = draw_icon(online)
        if self._titles:
            self.icon.title = self._tooltip

    def reapply(self) -> None:
        """Windows: Explorer (особливо одразу після входу) мовчки губить зміни значка, а pystray цього не бачить."""
        if sys.platform != "win32" or not self.icon.visible:
            return
        show = getattr(self.icon, "_show", None)  # NIM_ADD – якщо значок так і не додався; наявний він не чіпає
        if show is not None:
            show()
        self.set_state(self._online, self._tooltip)

    def notify(self, body: str, title: str) -> None:
        self.icon.notify(body, title)

    def stop(self) -> None:
        self.icon.stop()
