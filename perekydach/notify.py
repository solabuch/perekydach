"""Сповіщення: ноут – через значок у треї (pystray), нетбук – notify-send → dunst (лише екран, не телефон)."""
from __future__ import annotations

import html
import logging
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, icon_path: Path, tray_notify: Callable[[str, str], None]) -> None:
        self.icon_path = icon_path
        self._tray_notify = tray_notify

    def show(self, title: str, body: str, image: Path | None = None) -> None:
        """image – мініатюра у сповіщенні й кнопка «Відкрити» (на нетбуці)."""
        if sys.platform == "win32":
            try:
                self._tray_notify(body[:250], title[:60])  # межі балуна Windows
            except Exception as e:  # noqa: BLE001 – сповіщення не повинно валити доставку
                log.warning("сповіщення не показалось: %s", e)
            return
        threading.Thread(target=self._linux, args=(title, body, image), name="notify", daemon=True).start()

    def _linux(self, title: str, body: str, image: Path | None) -> None:
        args = ["notify-send", "-a", "Перекидач", "-i", str(image or self.icon_path)]
        if image is not None:
            args += ["-h", f"string:image-path:{image}", "-A", "open=Відкрити"]
        args += [html.escape(title, quote=False), html.escape(body, quote=False)]  # dunst розбирає розмітку
        try:
            # з кнопкою notify-send чекає, доки сповіщення не закриють або не натиснуть
            out = subprocess.run(args, capture_output=True, text=True, timeout=600).stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("notify-send: %s", e)
            return
        if image is not None and out == "open":
            subprocess.Popen(
                ["xdg-open", str(image)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
            )
