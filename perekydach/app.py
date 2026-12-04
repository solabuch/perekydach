"""Перекидач: трей + віконце. Ноут тримає тунель до нетбука, нетбук – хаб."""
from __future__ import annotations

import logging
import logging.handlers
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import IO

from . import config
from .core import Clip, Item, Queue, QueueFull, Seen, TooBig

if sys.platform == "win32":
    from . import clip_win as clip
else:
    from . import clip_x11 as clip

log = logging.getLogger("perekydach")

LATE = 30.0  # доставка пізніше за стільки секунд – окреме сповіщення «доставлено»
RAM_RESERVE = 32 * 1024 * 1024  # на нетбуці фото в RAM: лишати вільним хоча б стільки
HEAL_MS = 30_000  # Windows: як часто наново ставити значок


def _preview(text: str, limit: int = 140) -> str:
    line = re.sub(r"\s+", " ", text).strip()
    return line if len(line) <= limit else line[: limit - 1] + "…"


class App:
    def __init__(self, root: tk.Tk) -> None:
        from .notify import Notifier
        from .tray import Tray, draw_icon
        from .ui import Window

        self.root = root
        self._calls: queue.Queue[Callable[[], None]] = queue.Queue()
        self._work = ThreadPoolExecutor(max_workers=1, thread_name_prefix="work")  # очищення фото й доставка – по черзі
        self.peer = config.NAME[config.PEER]
        self.online = False
        self.restart_requested = False
        self.window = Window(root, self.peer, clip.read_clipboard, self.send, self.restart, self.quit)
        self.tray = Tray(
            f"Перекидач → {self.peer}",
            on_open=lambda: self.post(self.window.show),
            on_restart=lambda: self.post(self.restart),
            on_quit=lambda: self.post(self.quit),
        )
        icon_path = config.DATA / "icon.png"
        draw_icon(True, 128).save(icon_path)
        self.notifier = Notifier(icon_path, self.tray.notify)
        config.INBOX.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.outbox = Queue(config.DATA / "queue")
        self._show_flag = config.DATA / "show"  # другий запуск (ярлик, клавіша) лишає його – відкрити віконце
        self._show_flag.unlink(missing_ok=True)
        self._enqueue: Callable[[Item], None]
        self._stop: Callable[[], None]
        if config.ROLE == "laptop":
            self._init_laptop()
        else:
            self._init_netbook()
        self.tray.start()
        self._pump()
        self._refresh()
        if sys.platform == "win32":
            self.root.after(HEAL_MS, self._heal_icon)

    # ---- ролі ----
    def _init_laptop(self) -> None:
        from .link import Api, Link, Tunnel

        link = Link(
            Api(f"http://127.0.0.1:{config.LOCAL_PORT}"),
            self.outbox,
            Seen(config.DATA / "seen.txt"),
            on_item=self._incoming,
            on_delivered=self._delivered,
            on_state=lambda online: self.post(lambda: self._set_online(online)),
            on_failed=self._failed,
            tunnel=Tunnel(config.SSH_HOST, config.LOCAL_PORT, config.REMOTE, ssh=self._ssh_copy()),
        )
        link.start()
        self._enqueue = link.send
        self._stop = link.stop

    @staticmethod
    def _ssh_copy() -> str | None:
        """Своя копія ssh.exe для тунелю (її пускає повз VPN виняток у Mullvad); оновлюється разом з OpenSSH."""
        src, dst = config.SYSTEM_SSH, config.SSH_EXE
        if dst is None:
            return None
        try:
            if src is not None and src.exists():
                s = src.stat()
                d = dst.stat() if dst.exists() else None
                if d is None or d.st_size != s.st_size or int(d.st_mtime) != int(s.st_mtime):
                    shutil.copy2(src, dst)
                    log.info("копія ssh оновлена: %s", dst)
        except OSError as e:
            log.warning("копія ssh не оновилась: %s", e)
        if dst.exists():
            return str(dst)
        log.warning("копії ssh нема – тунель через системний ssh (з увімкненим Mullvad не з'єднається)")
        return None

    def _init_netbook(self) -> None:
        from .server import Hub, make_server, parse_listen

        self._link_inbox()
        hub = Hub(self.outbox, Seen(config.DATA / "seen.txt"), on_item=self._incoming, on_delivered=self._delivered)
        server = make_server(parse_listen(config.LISTEN), hub)
        threading.Thread(target=server.serve_forever, name="hub", daemon=True).start()
        log.info("хаб слухає %s", config.LISTEN)
        self._enqueue = hub.send

        def stop() -> None:
            hub.close()
            server.shutdown()
            server.server_close()
            if config.LISTEN.startswith("/"):
                Path(config.LISTEN).unlink(missing_ok=True)

        self._stop = stop

        def poll() -> None:  # чи ноут зараз на зв'язку – за його запитами до хаба
            if hub.peer_online != self.online:
                self._set_online(hub.peer_online)
            self.root.after(5000, poll)

        self.root.after(1000, poll)

    @staticmethod
    def _link_inbox() -> None:
        """~/Отримане → тека в RAM (якщо такого імені в домашній теці ще нема)."""
        link = config.INBOX_LINK
        if link is None:
            return
        if link.is_symlink():
            if link.resolve() != config.INBOX.resolve():
                log.warning("%s веде не в %s – не чіпаю", link, config.INBOX)
        elif link.exists():
            log.warning("%s уже є і це не посилання – не чіпаю; отримане в %s", link, config.INBOX)
        else:
            link.symlink_to(config.INBOX, target_is_directory=True)

    # ---- потоки → tk ----
    def post(self, fn: Callable[[], None]) -> None:
        self._calls.put(fn)

    def _pump(self) -> None:
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:  # noqa: BLE001 – одна помилка не має зупиняти решту
                log.exception("помилка в обробнику")
        if self._show_flag.exists():
            self._show_flag.unlink(missing_ok=True)
            self.window.show()
        self.root.after(200, self._pump)

    # ---- стан ----
    def _set_online(self, online: bool) -> None:
        self.online = online
        self._refresh()

    def _refresh(self) -> None:
        state = f"{self.peer} на зв'язку" if self.online else f"{self.peer} не на зв'язку"
        queued = len(self.outbox)
        if queued:
            state += f" · у черзі {queued}"
        self.tray.set_state(self.online, f"Перекидач · {state}")
        self.window.set_state(state)

    def _heal_icon(self) -> None:
        try:
            self.tray.reapply()
        except Exception:  # noqa: BLE001 – значок не має валити програму
            log.exception("значок не оновився")
        self.root.after(HEAL_MS, self._heal_icon)

    # ---- надсилання ----
    def send(self, clip_: Clip) -> None:
        self.window.set_status("готую фото…" if clip_.kind == "image" else "надсилаю…")
        self._work.submit(self._prepare, clip_)

    def _prepare(self, clip_: Clip) -> None:
        """Робочий потік: очищення фото на Atom може тривати кілька секунд."""
        try:
            item = Item.from_clip(config.ROLE, clip_)
            self._enqueue(item)
        except (TooBig, QueueFull, ValueError, OSError) as e:
            msg = f"не надіслано: {e}"
            log.warning(msg)
        except Exception:  # noqa: BLE001
            log.exception("підготовка не вдалась")
            msg = "не надіслано: внутрішня помилка (див. лог)"
        else:
            self.post(self._queued)
            return
        self.post(lambda: self.window.set_status(msg))

    def _queued(self) -> None:
        self.window.reset()
        self._refresh()
        if self.online:
            self.window.set_status("надсилаю…")
        else:
            self.window.set_status(f"{self.peer} не на зв'язку – у черзі, дійде, щойно з'явиться")
            self.window.hide_later(3000)

    def _delivered(self, item: Item) -> None:
        late = time.time() - item.ts > LATE
        if late:
            what = "Текст дійшов" if item.kind == "text" else "Фото дійшло"
            self.notifier.show("Доставлено", f"{what} на {self.peer}")

        def ui() -> None:
            self._refresh()
            self.window.set_status("✓ доставлено")
            if self.window.visible and not late:
                self.window.hide_later(900)

        self.post(ui)

    def _failed(self, item: Item, reason: str) -> None:
        self.notifier.show("Не доставлено", reason)
        self.post(lambda: (self._refresh(), self.window.set_status(f"не доставлено: {reason}")))

    # ---- отримання ----
    def _incoming(self, item: Item) -> None:
        self._work.submit(self._deliver, item)

    def _deliver(self, item: Item) -> None:
        """Робочий потік: у буфер, фото ще й у теку, сповіщення."""
        src = config.NAME_GEN[item.src]
        try:
            if item.kind == "text":
                where = self._to_clipboard(clip.write_text, item.text)
                self.notifier.show(f"Текст з {src}", f"{_preview(item.text)}\n· {where}")
            else:
                path = self._save(item)
                where = self._to_clipboard(clip.write_image, item.data)
                self.notifier.show(f"Фото з {src}", f"{where} · {path.name if path else 'файл не збережено'}", path)
        except Exception:  # noqa: BLE001
            log.exception("доставка %s не вдалась", item.describe())

    @staticmethod
    def _to_clipboard(write: Callable[[str], None] | Callable[[bytes], None], data: str | bytes) -> str:
        try:
            write(data)  # type: ignore[arg-type]
        except Exception as e:  # noqa: BLE001
            log.warning("у буфер не лягло: %s", e)
            return "у буфер не лягло"
        return "у буфері"

    def _save(self, item: Item) -> Path | None:
        folder = config.INBOX
        try:
            if config.ROLE == "netbook" and shutil.disk_usage(folder).free < len(item.data) + RAM_RESERVE:
                log.warning("мало місця в RAM – фото %s лише в буфер", item.describe())
                return None
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")  # час отримання: годинники пристроїв розходяться
            path = folder / f"{stamp}.{item.ext}"
            n = 2
            while path.exists():
                path = folder / f"{stamp}-{n}.{item.ext}"
                n += 1
            path.write_bytes(item.data)
            log.info("збережено %s у %s", item.describe(), path.name)
            return path
        except OSError as e:
            log.warning("фото не збереглось: %s", e)
            return None

    # ---- вихід ----
    def restart(self) -> None:
        """Новий процес стартує в main() уже після зняття замка."""
        log.info("перезапуск")
        self.restart_requested = True
        self.quit()

    def quit(self) -> None:
        log.info("вихід")
        try:
            self._stop()
        finally:
            self.tray.stop()
            self._work.shutdown(wait=False, cancel_futures=True)
            self.root.quit()


def _setup_logging(path: Path) -> None:
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=512 * 1024, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def _instance_lock(path: Path) -> IO[str] | None:
    """Другий запуск – одразу вихід. Замок тримається, поки живий процес."""
    f = open(path, "a", encoding="ascii")  # noqa: SIM115 – тримається до кінця процесу
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main() -> int:
    config.DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    _setup_logging(config.DATA / "perekydach.log")
    lock = _instance_lock(config.DATA / "lock")
    if lock is None:
        (config.DATA / "show").touch()  # уже запущений екземпляр побачить і відкриє віконце
        return 0
    log.info("старт: %s", config.ROLE)
    root = tk.Tk(className="Perekydach")
    root.withdraw()
    root.report_callback_exception = lambda *exc: log.error("помилка в інтерфейсі", exc_info=exc)  # type: ignore[method-assign]
    app: App | None = None
    try:
        app = App(root)
        root.mainloop()
    except Exception:
        log.exception("аварія")
        raise
    finally:
        lock.close()
    if app is not None and app.restart_requested:
        _respawn()
    return 0


def _respawn() -> None:
    """Запуск нової копії: окремий процес, що переживе цей (без консолі – той самий pythonw)."""
    cmd = [sys.executable, "-m", "perekydach"]
    cwd = Path(__file__).resolve().parent.parent
    devnull = subprocess.DEVNULL
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(cmd, cwd=cwd, stdin=devnull, stdout=devnull, stderr=devnull, creationflags=flags)
    else:
        subprocess.Popen(cmd, cwd=cwd, stdin=devnull, stdout=devnull, stderr=devnull, start_new_session=True)
    log.info("нова копія запущена")
