"""Налаштування Перекидача. Роль – за платформою: Windows – ноут, Linux – нетбук."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROLE = "laptop" if sys.platform == "win32" else "netbook"
PEER = "netbook" if ROLE == "laptop" else "laptop"
NAME = {"laptop": "ноут", "netbook": "нетбук"}
NAME_GEN = {"laptop": "ноута", "netbook": "нетбука"}

# ноут: локальний кінець тунелю і що на нетбуці (Unix-сокет хаба або 'host:port', якщо сокет не прокидається)
LOCAL_PORT = int(os.environ.get("PEREKYDACH_PORT", "47321"))
SSH_HOST = os.environ.get("PEREKYDACH_SSH_HOST", "nb")
REMOTE = os.environ.get("PEREKYDACH_REMOTE", "/run/user/1000/perekydach/http.sock")

if ROLE == "laptop":
    DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Perekydach"  # черга, лог
    INBOX = Path(os.environ.get("PEREKYDACH_INBOX", r"S:\Отримане"))
    INBOX_LINK: Path | None = None
    LISTEN = ""
    # тунель іде через власну копію ssh.exe: її, і лише її, Mullvad пускає повз VPN (split tunneling) до нетбука вдома
    SYSTEM_SSH: Path | None = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    SSH_EXE: Path | None = Path(os.environ.get("PEREKYDACH_SSH", str(DATA / "perekydach-ssh.exe")))
else:
    # нетбук: усе в RAM (/run/user/1000) – не пишеться на SSD, не йде в бекап, зникає після перезавантаження
    _RUN = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    DATA = _RUN / "perekydach"
    INBOX = _RUN / "Отримане"
    INBOX_LINK = Path.home() / "Отримане"
    LISTEN = os.environ.get("PEREKYDACH_LISTEN", str(DATA / "http.sock"))
    SYSTEM_SSH = None
    SSH_EXE = None
