"""Віконце Перекидача: Ctrl+V – текст або фото (з прев'ю), Ctrl+Enter – надіслати, Esc – сховати."""
from __future__ import annotations

import base64
import io
import logging
import sys
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from PIL import Image, ImageOps

from .core import Clip

log = logging.getLogger(__name__)

PREVIEW = (320, 200)
WIN = sys.platform == "win32"

# Ctrl+V/C/X/Z/A за фізичною клавішею: в українській розкладці tk бачить «м» замість «v», і стандартні прив'язки мовчать.
# keycode → (латинська літера, дія)
_KEYS: dict[int, tuple[str, str]] = (
    {86: ("v", "<<Paste>>"), 67: ("c", "<<Copy>>"), 88: ("x", "<<Cut>>"), 90: ("z", "<<Undo>>"), 65: ("a", "all")}
    if WIN
    else {55: ("v", "<<Paste>>"), 54: ("c", "<<Copy>>"), 53: ("x", "<<Cut>>"), 52: ("z", "<<Undo>>"), 38: ("a", "all")}
)


class Window:
    def __init__(
        self,
        root: tk.Tk,
        peer: str,
        read_clip: Callable[[], Clip | None],
        on_send: Callable[[Clip], None],
        on_restart: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self.root = root
        self._read_clip = read_clip
        self._on_send = on_send
        self._image: bytes | None = None
        self._photo: tk.PhotoImage | None = None
        self._hide_job: str | None = None

        root.title(f"Перекидач → {peer}")
        root.resizable(False, False)
        if not WIN:
            ttk.Style(root).theme_use("clam")
            try:
                root.attributes("-type", "dialog")  # i3 робить діалоги плаваючими
            except tk.TclError:
                pass
        root.protocol("WM_DELETE_WINDOW", self.hide)

        frame = ttk.Frame(root, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"Вставте текст або фото (Ctrl+V) – полетить на {peer}").pack(anchor="w")
        self._body = ttk.Frame(frame)
        self._body.pack(fill="both", expand=True, pady=6)
        self.text = tk.Text(self._body, width=48, height=7, wrap="word", undo=True, font="TkDefaultFont")
        self.text.pack(fill="both", expand=True)
        self._preview = ttk.Label(self._body, anchor="center")

        self._status = ttk.Label(frame, text="")
        self._status.pack(anchor="w")
        self._state = ttk.Label(frame, text="", foreground="#777777")
        self._state.pack(anchor="w")

        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Вийти", command=on_quit).pack(side="left")
        ttk.Button(bar, text="Перезапустити", command=on_restart).pack(side="left", padx=6)
        ttk.Button(bar, text="Надіслати (Ctrl+Enter)", command=self.send).pack(side="right")
        ttk.Button(bar, text="Надіслати буфер", command=self.send_clipboard).pack(side="right", padx=6)

        self.text.bind("<<Paste>>", self._paste)
        self.text.bind("<Control-Return>", self.send)  # раніше за класову <Return>, що вставила б перенос
        root.bind("<<Paste>>", self._paste)
        root.bind("<Control-Return>", self.send)
        root.bind("<Control-KP_Enter>", self.send)
        root.bind("<Control-KeyPress>", self._layout_keys)
        root.bind("<Escape>", lambda _e: self.hide())
        root.bind("<Delete>", self._drop_image)
        root.bind("<BackSpace>", self._drop_image)

    # ---- показ ----
    def show(self) -> None:
        self._cancel_hide()
        self.root.deiconify()
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        # ноут – біля трею внизу праворуч, нетбук – під панеллю вгорі праворуч
        x, y = (sw - w - 24, sh - h - 90) if WIN else (sw - w - 12, 40)
        self.root.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        (self._preview if self._image else self.text).focus_set()

    def hide(self) -> None:
        self._cancel_hide()
        self.root.withdraw()

    def hide_later(self, ms: int) -> None:
        self._cancel_hide()
        self._hide_job = self.root.after(ms, self.hide)

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None

    @property
    def visible(self) -> bool:
        return self.root.state() != "withdrawn"

    # ---- стан ----
    def set_status(self, text: str) -> None:
        self._status.configure(text=text)

    def set_state(self, text: str) -> None:
        self._state.configure(text=text)

    def reset(self) -> None:
        """Після надсилання: порожнє поле."""
        self.text.delete("1.0", "end")
        self._clear_image()

    # ---- вставка ----
    def _layout_keys(self, event: tk.Event[tk.Misc]) -> str | None:
        hit = _KEYS.get(event.keycode)
        if hit is None or event.keysym.lower() == hit[0]:
            return None  # латинська розкладка – працюють звичайні прив'язки
        if hit[1] == "all":
            self.text.tag_add("sel", "1.0", "end-1c")
        else:
            event.widget.event_generate(hit[1])
        return "break"

    def _paste(self, _event: object = None) -> str:
        try:
            clip = self._read_clip()
        except Exception as e:  # noqa: BLE001
            log.warning("буфер не прочитався: %s", e)
            self.set_status("буфер не прочитався")
            return "break"
        if clip is None:
            self.set_status("у буфері нема ні тексту, ні фото")
        elif clip.kind == "image":
            self.set_image(clip.image)
        else:
            self._clear_image()
            try:
                self.text.delete("sel.first", "sel.last")
            except tk.TclError:
                pass  # нічого не виділено
            self.text.insert("insert", clip.text)
            self.text.see("insert")
            self.set_status("")
        return "break"

    def set_image(self, raw: bytes) -> None:
        try:
            with Image.open(io.BytesIO(raw)) as src:
                img = ImageOps.exif_transpose(src)
            full = img.size
            img.thumbnail(PREVIEW)
            buf = io.BytesIO()
            img.convert("RGBA").save(buf, "PNG")
        except Exception as e:  # noqa: BLE001 – будь-що, що Pillow не розібрав
            self.set_status(f"це не картинка: {e}")
            return
        self._photo = tk.PhotoImage(data=base64.b64encode(buf.getvalue()))
        self._image = raw
        self.text.pack_forget()
        self._preview.configure(image=self._photo)
        self._preview.pack(fill="both", expand=True)
        self._preview.focus_set()
        self.set_status(f"фото {full[0]}×{full[1]}, {len(raw) / 2**20:.1f} МБ · Delete – прибрати")

    def _clear_image(self) -> None:
        if self._image is None:
            return
        self._image = None
        self._photo = None
        self._preview.pack_forget()
        self.text.pack(fill="both", expand=True)
        self.text.focus_set()

    def _drop_image(self, _event: object = None) -> str | None:
        if self._image is None:
            return None  # звичайне стирання тексту
        self._clear_image()
        self.set_status("")
        return "break"

    # ---- надсилання ----
    def send(self, _event: object = None) -> str:
        if self._image is not None:
            clip = Clip("image", image=self._image)
        else:
            text = self.text.get("1.0", "end-1c")
            if not text.strip():
                self.set_status("нема що надсилати – вставте текст або фото")
                return "break"
            clip = Clip("text", text=text)
        self._on_send(clip)
        return "break"

    def send_clipboard(self) -> None:
        try:
            clip = self._read_clip()
        except Exception as e:  # noqa: BLE001
            log.warning("буфер не прочитався: %s", e)
            clip = None
        if clip is None:
            self.set_status("у буфері нема ні тексту, ні фото")
            return
        self._on_send(clip)
