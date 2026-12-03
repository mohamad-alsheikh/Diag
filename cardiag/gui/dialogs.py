"""Message dialogs that lay out correctly in Arabic (right-to-left) and English.

Windows' own message boxes always align text to the left and put Arabic
punctuation on the wrong side, so CarDiag draws its own small dialogs.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..i18n import Translator

ICONS = {"info": "::tk::icons::information", "warning": "::tk::icons::warning",
         "error": "::tk::icons::error", "question": "::tk::icons::question"}
STYLE_FONTS = {
    "intro": ("Segoe UI", 10),
    "normal": ("Segoe UI", 10),
    "heading": ("Segoe UI", 10, "bold"),
    "item": ("Segoe UI", 10),
    "warning": ("Segoe UI", 10, "bold"),
}
STYLE_COLORS = {"warning": "#b71c1c"}


class MessageDialog(tk.Toplevel):
    def __init__(self, parent, tr: Translator, title: str, body, buttons,
                 icon: str = "info", default=None, cancel=None, width: int = 70):
        super().__init__(parent)
        self.tr = tr
        self.result = cancel
        self.withdraw()
        self.title(title)
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        rtl = tr.rtl
        start, end = ("right", "left") if rtl else ("left", "right")
        anchor = "e" if rtl else "w"

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        top = ttk.Frame(outer)
        top.pack(fill="both", expand=True)
        if icon in ICONS:
            ttk.Label(top, image=ICONS[icon]).pack(side=start, anchor="n", padx=(0, 12) if not rtl else (12, 0))
        text_frame = ttk.Frame(top)
        text_frame.pack(side=start, fill="both", expand=True)

        if isinstance(body, str):
            body = [("normal", p) for p in body.split("\n\n")]
        for style, text in body:
            pady = (8, 1) if style == "heading" else (6, 0) if style == "warning" else (2, 0)
            indent = 14 if style == "item" else 0
            ttk.Label(text_frame, text=tr.ui(text, width=width - (3 if indent else 0)),
                      font=STYLE_FONTS.get(style, STYLE_FONTS["normal"]),
                      foreground=STYLE_COLORS.get(style, ""),
                      justify="right" if rtl else "left").pack(
                anchor=anchor, pady=pady, padx=(0, indent) if rtl else (indent, 0))

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(16, 0))
        self._buttons = {}
        for value, label in reversed(buttons):
            b = ttk.Button(btns, text=tr.ui(label), command=lambda v=value: self._close(v))
            b.pack(side=end, padx=4)
            self._buttons[value] = b
        if default in self._buttons:
            self._buttons[default].focus_set()
            self.bind("<Return>", lambda e: self._close(default))
        self.bind("<Escape>", lambda e: self._close(cancel))
        self.protocol("WM_DELETE_WINDOW", lambda: self._close(cancel))

        self.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(f"+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 3)}")
        self.deiconify()
        self.grab_set()

    def _close(self, value):
        self.result = value
        self.grab_release()
        self.destroy()

    def show(self):
        self.wait_window(self)
        return self.result


def ask(parent, tr, title, body, buttons, icon="question", default=None, cancel=None, width=70):
    return MessageDialog(parent, tr, title, body, buttons, icon, default, cancel, width).show()


def ask_yes_no(parent, tr, title, body, icon="question", default=False) -> bool:
    return bool(ask(parent, tr, title, body,
                    [(True, tr("dialog.yes")), (False, tr("dialog.no"))],
                    icon=icon, default=default, cancel=False))


def message(parent, tr, title, body, icon="info"):
    ask(parent, tr, title, body, [(True, tr("dialog.ok"))], icon=icon, default=True, cancel=True)
