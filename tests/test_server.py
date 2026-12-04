"""Хаб і зв'язок ноута з ним (без ssh): 403, дедуп, long-poll, ack, черга після рестарту, офлайн → онлайн."""
from __future__ import annotations

import http.client
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from perekydach.core import Clip, Item, Queue, Seen
from perekydach.link import Api, Link
from perekydach.server import Hub, make_server


def _text(src: str, text: str) -> Item:
    return Item.from_clip(src, Clip("text", text=text))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HubFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.got: list[Item] = []
        self.delivered: list[Item] = []
        self.servers: list[object] = []

    def tearDown(self) -> None:
        for srv in self.servers:
            srv.shutdown()  # type: ignore[attr-defined]
            srv.server_close()  # type: ignore[attr-defined]
        self._tmp.cleanup()

    def start_hub(self, port: int = 0) -> tuple[Hub, str]:
        hub = Hub(Queue(self.dir / "hub-q"), Seen(self.dir / "hub-seen.txt"), self.got.append, self.delivered.append)
        srv = make_server(("127.0.0.1", port), hub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        return hub, f"http://127.0.0.1:{srv.server_address[1]}"  # type: ignore[attr-defined]


class HubTest(HubFixture):
    def test_forbidden_without_header(self) -> None:
        _, base = self.start_hub()
        for req in (
            urllib.request.Request(base + "/api/ping"),
            urllib.request.Request(base + "/api/send", data=b"{}", method="POST"),
        ):
            with self.subTest(url=req.full_url), self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 403)

    def test_send_dedup(self) -> None:
        _, base = self.start_hub()
        api = Api(base)
        item = _text("laptop", "привіт")
        self.assertTrue(api.send(item))
        self.assertFalse(api.send(item))
        self.assertEqual([i.id for i in self.got], [item.id])

    def test_bad_item_400(self) -> None:
        _, base = self.start_hub()
        req = urllib.request.Request(
            base + "/api/send", data=b'{"id": "x"}', method="POST", headers={"X-Perekydach": "1"}
        )
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 400)

    def test_wait_ack_and_wakeup(self) -> None:
        hub, base = self.start_hub()
        api = Api(base)
        self.assertEqual(api.wait(0.2), [])
        result: list[list[Item]] = []
        t = threading.Thread(target=lambda: result.append(api.wait(10)))
        started = time.monotonic()
        t.start()
        time.sleep(0.3)
        item = _text("netbook", "з нетбука")
        hub.send(item)
        t.join(5)
        self.assertLess(time.monotonic() - started, 3)  # розбудило, а не таймаут
        self.assertEqual([i.id for i in result[0]], [item.id])
        self.assertTrue(hub.peer_online)
        api.ack([item.id])
        self.assertEqual([i.id for i in self.delivered], [item.id])
        self.assertEqual(hub.queued(), 0)

    def test_queue_survives_restart(self) -> None:
        hub, _ = self.start_hub()
        item = _text("netbook", "переживе рестарт")
        hub.send(item)
        hub2 = Hub(Queue(self.dir / "hub-q"), Seen(self.dir / "hub-seen.txt"), self.got.append, self.delivered.append)
        self.assertEqual([i.id for i in hub2.wait(0.1)], [item.id])


class LinkTest(HubFixture):
    def test_offline_then_online_both_ways(self) -> None:
        port = _free_port()
        laptop_got: list[Item] = []
        states: list[bool] = []
        link = Link(
            Api(f"http://127.0.0.1:{port}"),
            Queue(self.dir / "laptop-q"),
            Seen(self.dir / "laptop-seen.txt"),
            on_item=laptop_got.append,
            on_delivered=lambda _i: None,
            on_state=states.append,
            on_failed=lambda _i, _r: None,
            retry=0.2,
        )
        link.start()
        self.addCleanup(link.stop)
        up = _text("laptop", "поки нетбук спить")
        link.send(up)
        time.sleep(0.5)
        self.assertEqual(self.got, [])  # хаба ще нема – лежить у черзі
        self.assertEqual(len(link.outbox), 1)

        hub, _ = self.start_hub(port)
        down = _text("netbook", "з нетбука на ноут")
        hub.send(down)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (self.got and laptop_got and hub.queued() == 0):
            time.sleep(0.1)
        self.assertEqual([i.id for i in self.got], [up.id])
        self.assertEqual([i.id for i in laptop_got], [down.id])
        self.assertEqual(len(link.outbox), 0)
        self.assertEqual(hub.queued(), 0)
        self.assertIn(True, states)


@unittest.skipUnless(sys.platform != "win32" and hasattr(socket, "AF_UNIX"), "Unix-сокет – лише на нетбуці")
class UnixSocketTest(HubFixture):
    def test_unix_socket_private_and_working(self) -> None:
        path = self.dir / "run" / "http.sock"
        hub = Hub(Queue(self.dir / "q"), Seen(self.dir / "s.txt"), self.got.append, self.delivered.append)
        srv = make_server(str(path), hub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

        class UnixConn(http.client.HTTPConnection):
            def connect(self) -> None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(str(path))

        conn = UnixConn("local")
        conn.request("GET", "/api/ping", headers={"X-Perekydach": "1"})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()


if __name__ == "__main__":
    unittest.main()
