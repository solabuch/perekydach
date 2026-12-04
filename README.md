# perekydach

A small tray app that throws text and pictures between two of my machines – a Windows laptop and an old Debian netbook running i3 – with a notification on arrival. "Perekydach" is Ukrainian for "the thing that throws stuff over".

The UI and the [detailed notes](README.uk.md) are in Ukrainian.

## How it works

- **The netbook is the hub:** a small HTTP server on a **Unix socket** (`/run/user/<uid>/perekydach/http.sock`) – no TCP port is opened on the network.
- **The laptop connects through SSH:** it keeps `ssh -N -L 127.0.0.1:<port>:<socket> <host>` alive (reconnecting with a 5 → 60 s backoff) and long-polls the hub for items addressed to it. Whatever is sent while the other side is offline waits in a queue and arrives later – both ways.
- Every request must carry an `X-Perekydach: 1` header, otherwise 403 – a browser page on either machine can't post to the hub.
- **Privacy by default:** pictures are re-encoded without metadata (EXIF, GPS, ICC profile, text chunks); text is stripped of invisible marker characters; logs never contain the content; on the netbook everything lives in RAM (`/run/user`), not on disk.
- **Arrival:** the item goes straight to the clipboard (Win32 clipboard through ctypes on the laptop, `xclip` on X11) and a notification pops up (tray balloon / `notify-send`); pictures are also saved as files.
- **VPN-friendly:** if the laptop's VPN blocks the LAN, only the app's own copy of `ssh.exe` is excluded from the tunnel (split tunneling), so everything else stays in the VPN.

## UI

Click the tray icon → a small Tk window: paste text or a picture (preview shown), Ctrl+Enter to send, or "send clipboard" in one click. The icon is green while the other machine is reachable and grey when it isn't.

## Layout

```
perekydach/
  server.py   hub: HTTP over a Unix socket, queue, long-poll
  link.py     laptop side: SSH tunnel supervisor + HTTP client
  core.py     item model, picture re-encoding, text cleanup
  clip_win.py / clip_x11.py   clipboard backends
  tray.py / ui.py / notify.py tray icon, window, notifications
  app.py      wiring for both roles
tests/        hub, queue, long-poll and sanitizing tests (unittest)
install-laptop.ps1   venv + autostart on Windows
deploy-netbook.ps1   pack, copy over SSH and run netbook/setup.sh (no sudo)
```

## Run the tests

```bash
python -m unittest discover -s tests
```

Python 3.13, pystray, Pillow; the netbook side needs only Python, Pillow, `xclip` and `notify-send`.
