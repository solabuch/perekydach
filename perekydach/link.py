"""Ноут: ssh-тунель до хаба нетбука, відправник черги і приймач long-poll."""
from __future__ import annotations

import http.client
import json
import logging
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from .core import HEADER, Item, Queue, Seen

log = logging.getLogger(__name__)

# URLError і обриви – OSError; ValueError – зіпсована відповідь
NET_ERRORS = (OSError, http.client.HTTPException, ValueError)


class Api:
    """HTTP-клієнт хаба (через тунель – на 127.0.0.1:<порт>)."""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # повз системний проксі

    def _call(self, method: str, path: str, body: object = None, timeout: float = 30.0) -> dict[str, object]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.base + path, data=data, method=method, headers={HEADER: "1", "Content-Type": "application/json"}
        )
        with self._opener.open(req, timeout=timeout) as resp:
            out = json.loads(resp.read())
        if not isinstance(out, dict):
            raise ValueError("відповідь не об'єкт")
        return out

    def ping(self) -> dict[str, object]:
        return self._call("GET", "/api/ping", timeout=10)

    def send(self, item: Item) -> bool:
        """True – новий, False – хаб його вже мав."""
        return not self._call("POST", "/api/send", item.to_dict(), timeout=120).get("dup", False)

    def wait(self, timeout: float = 50.0) -> list[Item]:
        out = self._call("GET", f"/api/wait?timeout={timeout:g}", timeout=timeout + 15)
        raw = out.get("items", [])
        if not isinstance(raw, list):
            raise ValueError("items не список")
        return [Item.from_dict(d) for d in raw]

    def ack(self, ids: list[str]) -> None:
        self._call("POST", "/api/ack", {"ids": ids}, timeout=15)


class Tunnel:
    """Тримає `ssh -N -L 127.0.0.1:<порт>:<сокет хаба> nb`, перепідключає з паузою 5→60 с."""

    def __init__(self, host: str, local_port: int, remote: str, ssh: str | None = None) -> None:
        self.cmd = [
            ssh or shutil.which("ssh") or "ssh", "-N", "-T",
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=8",
            "-L", f"127.0.0.1:{local_port}:{remote}",
            host,
        ]  # fmt: skip
        self._stop = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread = threading.Thread(target=self._run, name="tunnel", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        pause = 5.0
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # без чорного вікна під pythonw
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._proc = subprocess.Popen(
                    self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    creationflags=flags,
                )  # fmt: skip
                _, err = self._proc.communicate()
                msg = err.decode(errors="replace").strip()[-300:] or "без повідомлення"
                log.warning("ssh-тунель закрився (код %s): %s", self._proc.returncode, msg)
            except OSError as e:
                log.error("ssh не запустився: %s", e)
            if self._stop.is_set():
                break
            if time.monotonic() - started > 60:
                pause = 5.0
            self._stop.wait(pause)
            pause = min(pause * 2, 60.0)

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(3)  # порт тунелю має звільнитись до старту нового процесу при перезапуску
            except subprocess.TimeoutExpired:
                log.warning("ssh-тунель не закрився за 3 с")


class Link:
    """Зв'язок ноута з хабом: черга на відправку (переживає офлайн) і приймач long-poll з дедупом."""

    def __init__(
        self,
        api: Api,
        outbox: Queue,
        seen: Seen,
        on_item: Callable[[Item], None],
        on_delivered: Callable[[Item], None],
        on_state: Callable[[bool], None],
        on_failed: Callable[[Item, str], None],
        tunnel: Tunnel | None = None,
        retry: float = 3.0,
    ) -> None:
        self.api = api
        self.outbox = outbox
        self.seen = seen
        self.tunnel = tunnel
        self.retry = retry
        self._on_item = on_item
        self._on_delivered = on_delivered
        self._on_state = on_state
        self._on_failed = on_failed
        self.online = False
        self._stop = threading.Event()
        self._kick = threading.Event()

    def start(self) -> None:
        if self.tunnel is not None:
            self.tunnel.start()
        threading.Thread(target=self._receive_loop, name="receive", daemon=True).start()
        threading.Thread(target=self._send_loop, name="send", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._kick.set()
        if self.tunnel is not None:
            self.tunnel.stop()

    def send(self, item: Item) -> None:
        self.outbox.put(item)
        log.info("у черзі на нетбук: %s", item.describe())
        self._kick.set()

    def _set_online(self, online: bool) -> None:
        if online == self.online:
            return
        self.online = online
        log.info("нетбук %s", "на зв'язку" if online else "недоступний")
        if online:
            self._kick.set()
        self._on_state(online)

    def _receive_loop(self) -> None:
        while not self._stop.is_set():
            try:
                if not self.online:  # швидка перевірка, щоб значок позеленів одразу, а не після 50 с long-poll
                    self.api.ping()
                    self._set_online(True)
                items = self.api.wait(50.0)
            except NET_ERRORS as e:
                if self.online:
                    log.info("приймач: %s", e)
                self._set_online(False)
                self._stop.wait(self.retry)
                continue
            self._set_online(True)
            if not items:
                continue
            for item in items:
                if item.id in self.seen:
                    log.info("повтор: %s", item.describe())
                    continue
                self.seen.add(item.id)
                log.info("отримано з нетбука: %s", item.describe())
                self._on_item(item)
            try:
                self.api.ack([i.id for i in items])
            except NET_ERRORS as e:
                log.warning("ack не дійшов (%s) – прийде повтор, його відсіє дедуп", e)

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            self._kick.wait(30.0)
            self._kick.clear()
            while not self._stop.is_set():
                batch = self.outbox.items(1)
                if not batch:
                    break
                item = batch[0]
                try:
                    self.api.send(item)
                except urllib.error.HTTPError as e:
                    if 400 <= e.code < 500:  # хаб такий елемент ніколи не прийме – не крутити його вічно
                        log.error("нетбук відхилив %s: HTTP %s", item.describe(), e.code)
                        self.outbox.remove([item.id])
                        self._on_failed(item, f"нетбук відхилив (HTTP {e.code})")
                        continue
                    self._set_online(False)
                    break
                except NET_ERRORS as e:
                    log.info("відправку відкладено (%s): %s", e, item.describe())
                    self._set_online(False)
                    break
                self.outbox.remove([item.id])
                log.info("доставлено на нетбук: %s", item.describe())
                self._set_online(True)
                self._on_delivered(item)
