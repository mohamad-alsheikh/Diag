"""Draw a ReportData as a PDF (A4), in Arabic (right-to-left) or English.

Arabic letters must be joined (reshaped) and the line put in visual order
before a PDF can show it; arabic_reshaper and python-bidi do that. Long text
is wrapped here first, in reading order, and each line is shaped separately,
so wrapped Arabic lines stay in the right order.

Fonts: Arial (or Tahoma / Segoe UI) from the Windows font folder. They contain
Arabic letters. They are used from the system, not copied into this project.
"""

from __future__ import annotations

import os
from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from fpdf import FPDF
from fpdf.enums import XPos, YPos

from ..i18n import has_arabic, protect_ltr_runs
from .model import ReportData

FONT_CANDIDATES = [("arial.ttf", "arialbd.ttf"), ("tahoma.ttf", "tahomabd.ttf"),
                   ("segoeui.ttf", "segoeuib.ttf")]

KIND_COLORS = {"Stored": (198, 40, 40), "Pending": (239, 108, 0), "Permanent": (106, 27, 154),
               "History": (69, 90, 100)}
GREY = (110, 110, 110)
LINE = (190, 190, 190)
HEADER_FILL = (235, 238, 243)
WARNING_RED = (183, 28, 28)


class ReportError(Exception):
    def __init__(self, message: str = "", key: str | None = None):
        super().__init__(message)
        self.key = key


def visual_line(text: str, rtl: bool) -> str:
    """One line in reading order -> the order a PDF must draw it in.

    Text without Arabic letters is drawn as-is (left-to-right), even in an
    Arabic report: module names, codes and numbers keep their brackets and
    minus signs in place. In Arabic lines, letters are joined (reshaped) and
    runs of Latin letters / digits are kept together as left-to-right blocks.
    """
    if not text or not has_arabic(text):
        return text or ""
    return get_display(arabic_reshaper.reshape(protect_ltr_runs(text)),
                       base_dir="R" if rtl else "L")


def find_fonts() -> tuple[str, str]:
    folders = []
    if os.environ.get("CARDIAG_FONT_DIR"):
        folders.append(Path(os.environ["CARDIAG_FONT_DIR"]))
    folders.append(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")
    for folder in folders:
        for regular, bold in FONT_CANDIDATES:
            r, b = folder / regular, folder / bold
            if r.exists():
                return str(r), str(b if b.exists() else r)
    raise ReportError("No Arabic-capable font found (looked for Arial, Tahoma, Segoe UI).",
                      key="font_unavailable")


class _Pdf(FPDF):
    def __init__(self, report: ReportData, shaper):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.report = report
        self.shape = shaper

    def footer(self):
        self.set_y(-14)
        self.set_font("Body", size=8)
        self.set_text_color(*GREY)
        page = self.shape(self.report.page_label.format(page=self.page_no()))
        foot = self.shape(self.report.footer)
        w = self.epw
        if self.report.rtl:
            self.cell(w, 4, foot, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.cell(w, 4, page, align="L")
        else:
            self.cell(w, 4, foot, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.cell(w, 4, page, align="R")


class PdfWriter:
    LINE_H = 5.2

    def __init__(self, report: ReportData):
        self.r = report
        self.rtl = report.rtl
        self.start = "R" if self.rtl else "L"
        self.drawn: list[str] = []          # every text drawn, in reading order (for tests)
        regular, bold = find_fonts()
        self.pdf = _Pdf(report, self.shape)
        self.pdf.add_font("Body", "", regular)
        self.pdf.add_font("Body", "B", bold)
        self.pdf.set_margins(15, 15, 15)
        self.pdf.set_auto_page_break(True, margin=20)
        self.pdf.set_title(report.title)
        self.pdf.set_creator("CarDiag")

    # ------------------------------------------------------------ text helpers
    def shape(self, text: str) -> str:
        return visual_line(text, self.rtl)

    def wrap(self, text: str, width: float) -> list[str]:
        """Split text (reading order) into lines that fit 'width' mm."""
        out = []
        for para in str(text).split("\n"):
            words = para.split(" ")
            line = ""
            for word in words:
                cand = f"{line} {word}" if line else word
                if line and self.pdf.get_string_width(self.shape(cand)) > width:
                    out.append(line)
                    line = word
                else:
                    line = cand
            out.append(line)
        return out

    def text_line(self, text: str, size=10, bold=False, color=(0, 0, 0), h=None, align=None):
        self.pdf.set_font("Body", "B" if bold else "", size)
        self.pdf.set_text_color(*color)
        for line in self.wrap(text, self.pdf.epw):
            self.drawn.append(line)
            self.pdf.cell(self.pdf.epw, h or self.LINE_H + 0.6, self.shape(line),
                          align=align or self.start, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def heading(self, text: str, color=(20, 40, 80)):
        if self.pdf.get_y() > self.pdf.h - 45:
            self.pdf.add_page()
        self.pdf.ln(3)
        self.text_line(text, size=13, bold=True, color=color, h=8)
        y = self.pdf.get_y()
        self.pdf.set_draw_color(*LINE)
        self.pdf.line(self.pdf.l_margin, y, self.pdf.w - self.pdf.r_margin, y)
        self.pdf.ln(2)

    # ------------------------------------------------------------ tables
    def table(self, headers, rows, widths, colors=None, size=9.5):
        """Draw a table. 'widths' in mm, in reading order. Columns are mirrored
        for right-to-left reports, so the first column is on the right."""
        order = list(range(len(widths)))
        if self.rtl:
            order.reverse()
        x0 = self.pdf.l_margin
        pad = 1.6

        def draw_row(cells, bold=False, fill=None, color=(0, 0, 0)):
            self.pdf.set_font("Body", "B" if bold else "", size)
            wrapped = [self.wrap(c, widths[i] - 2 * pad) for i, c in enumerate(cells)]
            height = max(len(w) for w in wrapped) * self.LINE_H + 2
            if self.pdf.get_y() + height > self.pdf.page_break_trigger:
                self.pdf.add_page()
                if not bold:
                    draw_row(headers, bold=True, fill=HEADER_FILL)
                    self.pdf.set_font("Body", "", size)
            y = self.pdf.get_y()
            x = x0
            for i in order:
                w = widths[i]
                self.pdf.set_draw_color(*LINE)
                if fill:
                    self.pdf.set_fill_color(*fill)
                self.pdf.rect(x, y, w, height, style="DF" if fill else "D")
                self.pdf.set_text_color(*(color if not isinstance(color, list) else color[i]))
                self.pdf.set_xy(x + pad, y + 1)
                for line in wrapped[i]:
                    self.drawn.append(line)
                    self.pdf.cell(w - 2 * pad, self.LINE_H, self.shape(line), align=self.start,
                                  new_x=XPos.LEFT, new_y=YPos.NEXT)
                x += w
            self.pdf.set_xy(x0, y + height)

        draw_row(headers, bold=True, fill=HEADER_FILL)
        for idx, row in enumerate(rows):
            draw_row(row, color=colors[idx] if colors else (0, 0, 0))

    def key_values(self, pairs, key_w=55):
        val_w = self.pdf.epw - key_w
        for key, value in pairs:
            self.pdf.set_font("Body", "", 10)
            lines = self.wrap(value, val_w - 2)
            h = max(1, len(lines)) * (self.LINE_H + 0.6)
            if self.pdf.get_y() + h > self.pdf.page_break_trigger:
                self.pdf.add_page()
            y = self.pdf.get_y()
            key_x = self.pdf.w - self.pdf.r_margin - key_w if self.rtl else self.pdf.l_margin
            val_x = self.pdf.l_margin if self.rtl else self.pdf.l_margin + key_w
            self.pdf.set_xy(key_x, y)
            self.pdf.set_font("Body", "B", 10)
            self.pdf.set_text_color(60, 60, 60)
            self.drawn.append(key)
            self.pdf.cell(key_w, self.LINE_H + 0.6, self.shape(key), align=self.start)
            self.pdf.set_font("Body", "", 10)
            self.pdf.set_text_color(0, 0, 0)
            for i, line in enumerate(lines):
                self.drawn.append(line)
                self.pdf.set_xy(val_x, y + i * (self.LINE_H + 0.6))
                self.pdf.cell(val_w, self.LINE_H + 0.6, self.shape(line), align=self.start)
            self.pdf.set_xy(self.pdf.l_margin, y + h)

    # ------------------------------------------------------------ document
    def build(self):
        r, pdf = self.r, self.pdf
        pdf.add_page()
        self.text_line(r.title, size=18, bold=True, color=(20, 40, 80), h=10)
        self.text_line(f"{r.date_label}: {r.date_text}", size=10, color=GREY)

        self.heading(r.vehicle_title)
        self.key_values(r.fields)
        if r.battery_warning:
            pdf.ln(1)
            self.text_line(r.battery_warning, size=10, bold=True, color=WARNING_RED)
        if r.modules:
            pdf.ln(1)
            self.text_line(r.modules_title, size=10, bold=True, color=(60, 60, 60))
            for m in r.modules:
                self.text_line(f"• {m}", size=10)

        self.heading(r.codes_title)
        if r.codes_note:
            self.text_line(r.codes_note, size=10, color=GREY)
        self.code_groups(r.code_groups, [20, 48, pdf.epw - 68])

        self.modules_section()

        self.heading(r.live_title)
        if r.live_note:
            self.text_line(r.live_note, size=9.5, color=GREY)
        if r.live_rows:
            self.table(r.live_headers, r.live_rows, [pdf.epw - 70, 40, 30])

    def code_groups(self, groups, widths):
        r, pdf = self.r, self.pdf
        for g in groups:
            pdf.ln(1)
            self.text_line(g.title, size=11.5, bold=True, color=KIND_COLORS.get(g.kind, (0, 0, 0)))
            self.text_line(g.help, size=9, color=GREY)
            rows, colors = [], []
            for m in g.modules:
                for c in m.codes:
                    rows.append((c.code, m.label, c.description))
                    desc_color = (0, 0, 0) if c.status == "known" else GREY
                    colors.append([KIND_COLORS.get(g.kind, (0, 0, 0)), (0, 0, 0), desc_color])
            self.table(r.code_headers, rows, widths, colors)
            pdf.ln(2)

    def modules_section(self):
        r, pdf = self.r, self.pdf
        self.heading(r.scan_title)
        if r.scan_note:
            self.text_line(r.scan_note, size=10, color=GREY)
            return
        self.text_line(r.scan_legend, size=9, color=GREY)
        pdf.ln(1)
        colors = [[(0, 0, 0)] * 6 if answered else [GREY] * 6
                  for answered in r.module_rows_answered]
        self.table(r.module_headers, r.module_rows, [48, 30, 26, pdf.epw - 142, 14, 24], colors,
                   size=9)
        pdf.ln(2)
        self.text_line(r.module_codes_title, size=11.5, bold=True, color=(20, 40, 80))
        if r.module_codes_note:
            self.text_line(r.module_codes_note, size=10, color=GREY)
        self.code_groups(r.module_code_groups, [24, 56, pdf.epw - 80])

    def save(self, path: str) -> list[str]:
        self.build()
        tmp = f"{path}.tmp"
        self.pdf.output(tmp)
        os.replace(tmp, path)
        return self.drawn


def write_pdf(report: ReportData, path: str) -> list[str]:
    """Write the PDF and return every text line drawn (reading order)."""
    try:
        return PdfWriter(report).save(path)
    except ReportError:
        raise
    except OSError as e:
        raise ReportError(str(e)) from e
