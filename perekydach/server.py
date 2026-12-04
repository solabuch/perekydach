"""Хаб на нетбуці: HTTP поверх Unix-сокета (TCP – лише для тестів і запасного варіанта), черга нетбук → ноут з long-poll."""
from __future__ import annotations

import json
import logging
import os
import socketserver
import threading
import time
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .core import HEADER, MAX_BYTES, Item, Queue, Seen

log = logging.getLogger(__name__)

MAX_BODY = MAX_BYTES * 4 // 3 + 64 * 1024  # base64 + JSON-обгортка
ONLINE_GRACE = 70.0  # стільки секунд після останнього запиту ноут ще вважається на зв'язку


class Hub:
    """Логіка хаба без HTTP: прийом з ноута (з дедупом), черга для ноута, long-poll, ack."""

    def __init__(
        self,
        outbox: Queue,
        seen: Seen,
        on_item: Callable[[Item], None],
        on_delivered: Callable[[Item], None],
    ) -> None:
        self.outbox = outbox
        self.seen = seen
        self._on_item = on_item
        self._on_delivered = on_delivered
        self._cond = threading.Condition()
        self._waiters = 0
        self._last: float | None = None
        self._closed = False

    def _touch(self) -> None:
        self._last = time.monotonic()

    @property
    def peer_online(self) -> bool:
        """Ноут на зв'язку: зараз чекає на long-poll або звертався нещодавно."""
        if self._waiters > 0:
            return True
        return self._last is not None and time.monotonic() - self._last < ONLINE_GRACE

    def queued(self) -> int:
        return len(self.outbox)

    def send(self, item: Item) -> None:
        """Елемент з нетбука для ноута: у чергу й розбудити того, хто чекає."""
        self.outbox.put(item)
        log.info("у черзі на ноут: %s", item.describe())
        with self._cond:
            self._cond.notify_all()

    def accept(self, item: Item) -> bool:
        """Елемент з ноута. False – повтор, уже показували."""
        self._touch()
        if item.id in self.seen:
            return False
        self.seen.add(item.id)
        self._on_item(item)
        return True

    def wait(self, timeout: float, max_items: int = 1) -> list[Item]:
        """Long-poll: віддає найстаріші з черги, щойно вони є, або [] після timeout."""
        self._touch()
        deadline = time.monotonic() + timeout
        with self._cond:
            self._waiters += 1
            try:
                while True:
                    items = self.outbox.items(max_items)
                    left = deadline - time.monotonic()
                    if items or left <= 0 or self._closed:
                        return items
                    self._cond.wait(left)
            finally:
                self._waiters -= 1
                self._touch()

    def ack(self, ids: Iterable[str]) -> None:
        self._touch()
        for item in self.outbox.remove(ids):
            log.info("доставлено на ноут: %s", item.describe())
            self._on_delivered(item)

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


def make_handler(hub: Hub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "perekydach"
        sys_version = ""

        def _reply(self, code: int, body: dict[str, object]) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _allowed(self) -> bool:
            if self.headers.get(HEADER) == "1":
                return True
            log.warning("запит без заголовка %s: %s %s – 403", HEADER, self.command, self.path)
            self._reply(403, {"error": "forbidden"})
            return False

        def do_GET(self) -> None:  # noqa: N802 – так звуть у http.server
            if not self._allowed():
                return
            url = urlsplit(self.path)
            if url.path == "/api/ping":
                self._reply(200, {"ok": True, "queued": hub.queued()})
            elif url.path == "/api/wait":
                try:
                    timeout = min(max(float(parse_qs(url.query).get("timeout", ["50"])[0]), 0.0), 55.0)
                except ValueError:
                    timeout = 50.0
                items = hub.wait(timeout)
                self._reply(200, {"items": [i.to_dict() for i in items]})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._allowed():
                return
            try:
                length = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                self._reply(413, {"error": "too big"})
                return
            try:
                body = json.loads(self.rfile.read(length))
            except ValueError:
                self._reply(400, {"error": "bad json"})
                return
            path = urlsplit(self.path).path
            if path == "/api/send":
                try:
                    item = Item.from_dict(body)
                except ValueError as e:
                    log.warning("відхилено: %s", e)
                    self._reply(400, {"error": str(e)})
                    return
                new = hub.accept(item)
                log.info("%s з ноута: %s", "отримано" if new else "повтор", item.describe())
                self._reply(200, {"ok": True, "dup": not new})
            elif path == "/api/ack":
                ids = body.get("ids") if isinstance(body, dict) else None
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                    self._reply(400, {"error": "ids"})
                    return
                hub.ack(ids)
                self._reply(200, {"ok": True})
            else:
                self._reply(404, {"error": "not found"})

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 – сигнатура батька
            log.debug("http: " + format, *args)

        def address_string(self) -> str:
            return "local"  # у Unix-сокета адреси клієнта нема

    return Handler


class _TcpServer(ThreadingHTTPServer):
    daemon_threads = True


if hasattr(socketserver, "UnixStreamServer"):

    class _UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

        def get_request(self):  # type: ignore[no-untyped-def]  # адреса Unix-клієнта – порожній рядок, http.server це не любить
            sock, _ = self.socket.accept()
            return sock, ("local", 0)


def parse_listen(spec: str) -> str | tuple[str, int]:
    """'/шлях/до.sock' – Unix-сокет, 'host:port' – TCP."""
    if spec.startswith("/"):
        return spec
    host, _, port = spec.rpartition(":")
    return (host or "127.0.0.1", int(port))


def make_server(listen: str | tuple[str, int], hub: Hub) -> socketserver.BaseServer:
    handler = make_handler(hub)
    if isinstance(listen, tuple):
        return _TcpServer(listen, handler)
    path = Path(listen)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_socket():
        path.unlink()  # лишився від попереднього запуску
    old = os.umask(0o177)  # сокет одразу 600 – лише abc
    try:
        return _UnixServer(str(path), handler)
    finally:
        os.umask(old)
