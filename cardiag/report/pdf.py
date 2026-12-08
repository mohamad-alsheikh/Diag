"""Draw a ReportData as a PDF (A4), in Arabic (right-to-left) or English.

Arabic letters must be joined (reshaped) and the line put in visual order
before a PDF can show it; arabic_reshaper and python-bidi do that. Long text
is wrapped here first, in reading order, and each line is shaped separately,
so wrapped Arabic lines stay in the right order. In Arabic everything is
mirrored: the logo, table columns and labels start on the right.

Our own look: navy and teal, a small logo drawn with lines (no image file),
and the status icons drawn as shapes, so no font needs special symbols.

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
from ..quickscan import SYS_ERROR, SYS_FAULTS, SYS_NO_ANSWER, SYS_NOT_SCANNED, SYS_OK
from .model import ReportData

FONT_CANDIDATES = [("arial.ttf", "arialbd.ttf"), ("tahoma.ttf", "tahomabd.ttf"),
                   ("segoeui.ttf", "segoeuib.ttf")]

NAVY = (18, 52, 86)
TEAL = (13, 128, 120)
TEAL_LIGHT = (228, 243, 241)
HEAD_FILL = (238, 241, 245)
ZEBRA = (248, 250, 251)
GREY = (105, 112, 120)
LINE = (210, 215, 222)
BLACK = (25, 25, 25)
STATUS_COLORS = {SYS_OK: (46, 125, 50), SYS_FAULTS: (198, 40, 40),
                 SYS_NO_ANSWER: (150, 150, 150), SYS_ERROR: (220, 120, 0),
                 SYS_NOT_SCANNED: (150, 150, 150)}

TOP = 31            # body starts below the header (mm)
BOTTOM = 18         # room for the footer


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
    def __init__(self, writer: "PdfWriter"):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.writer = writer

    def header(self):
        self.writer.draw_header()

    def footer(self):
        self.writer.draw_footer()


class PdfWriter:
    LINE_H = 5.0

    def __init__(self, report: ReportData, total_pages: int | None = None):
        self.r = report
        self.rtl = report.rtl
        self.start = "R" if self.rtl else "L"
        self.end = "L" if self.rtl else "R"
        self.total = total_pages
        self.drawn: list[str] = []          # every text drawn, in reading order (for tests)
        regular, bold = find_fonts()
        self.pdf = _Pdf(self)
        self.pdf.add_font("Body", "", regular)
        self.pdf.add_font("Body", "B", bold)
        self.pdf.set_margins(15, TOP, 15)
        self.pdf.set_auto_page_break(True, margin=BOTTOM)
        self.pdf.set_title(report.title)
        self.pdf.set_creator("CarDiag")

    # ------------------------------------------------------------ helpers
    def shape(self, text: str) -> str:
        return visual_line(text, self.rtl)

    def font(self, size=10, bold=False, color=BLACK):
        self.pdf.set_font("Body", "B" if bold else "", size)
        self.pdf.set_text_color(*color)

    def wrap(self, text: str, width: float) -> list[str]:
        """Split text (reading order) into lines that fit 'width' mm."""
        out = []
        for para in str(text).split("\n"):
            line = ""
            for word in para.split(" "):
                cand = f"{line} {word}" if line else word
                if line and self.pdf.get_string_width(self.shape(cand)) > width:
                    out.append(line)
                    line = word
                else:
                    line = cand
            out.append(line)
        return out

    def x_for(self, x_ltr: float, w: float) -> float:
        """A box placed x_ltr mm from the start edge, mirrored in Arabic."""
        if self.rtl:
            return self.pdf.w - self.pdf.r_margin - x_ltr - w
        return self.pdf.l_margin + x_ltr

    def put(self, text: str, x_ltr: float, y: float, w: float, h: float, align=None):
        self.drawn.append(text)
        self.pdf.set_xy(self.x_for(x_ltr, w), y)
        self.pdf.cell(w, h, self.shape(text), align=align or self.start)

    def text_block(self, text: str, size=10, bold=False, color=BLACK, h=None):
        self.font(size, bold, color)
        for line in self.wrap(text, self.pdf.epw):
            self.drawn.append(line)
            self.pdf.cell(self.pdf.epw, h or self.LINE_H + 0.5, self.shape(line),
                          align=self.start, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def need(self, height: float):
        if self.pdf.get_y() + height > self.pdf.page_break_trigger:
            self.pdf.add_page()

    # ------------------------------------------------------------ page frame
    def logo(self, x: float, y: float, size: float = 9.0):
        """Our mark: a teal rounded square with a white pulse line."""
        pdf = self.pdf
        pdf.set_fill_color(*TEAL)
        pdf.rect(x, y, size, size, style="F", round_corners=True, corner_radius=1.8)
        pdf.set_draw_color(255, 255, 255)
        pdf.set_line_width(0.55)
        s = size / 9
        pts = [(1.2, 5.0), (3.0, 5.0), (3.9, 2.6), (5.1, 7.0), (6.0, 4.2), (7.8, 4.2)]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            pdf.line(x + x1 * s, y + y1 * s, x + x2 * s, y + y2 * s)
        pdf.set_line_width(0.2)

    def draw_header(self):
        pdf, r = self.pdf, self.r
        y = 9
        size = 9
        logo_x = pdf.w - pdf.r_margin - size if self.rtl else pdf.l_margin
        self.logo(logo_x, y, size)
        self.font(13, True, NAVY)
        name_w = 40
        name_x = logo_x - 2.5 - name_w if self.rtl else logo_x + size + 2.5
        pdf.set_xy(name_x, y + 1.2)
        pdf.cell(name_w, 6.5, r.app_name.split(" ")[0], align=self.start)
        # running line: vehicle | test time | report ID
        self.font(8.5, False, GREY)
        third = pdf.epw / 3
        for i, (text, align) in enumerate(zip(r.running, (self.start, "C", self.end))):
            self.put(text, i * third, y + size + 3, third, 5, align=align)
        pdf.set_draw_color(*TEAL)
        pdf.set_line_width(0.6)
        pdf.line(pdf.l_margin, y + size + 9, pdf.w - pdf.r_margin, y + size + 9)
        pdf.set_line_width(0.2)
        pdf.set_xy(pdf.l_margin, TOP)

    def draw_footer(self):
        pdf, r = self.pdf, self.r
        y = pdf.h - 13
        pdf.set_draw_color(*LINE)
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        self.font(8, False, GREY)
        total = self.total if self.total else pdf.page_no()
        page = r.page_label.format(page=pdf.page_no(), total=total)
        self.put(r.app_name, 0, y + 1.5, pdf.epw / 2, 5)
        self.put(page, pdf.epw / 2, y + 1.5, pdf.epw / 2, 5, align=self.end)

    # ------------------------------------------------------------ sections
    def section_title(self, text: str, size=13):
        self.need(22)
        pdf = self.pdf
        pdf.ln(3)
        y = pdf.get_y()
        pdf.set_fill_color(*TEAL)
        bar_x = pdf.w - pdf.r_margin - 1.4 if self.rtl else pdf.l_margin
        pdf.rect(bar_x, y + 1, 1.4, 5.5, style="F")
        self.font(size, True, NAVY)
        self.put(text, 3.5, y, pdf.epw - 3.5, 7.5)
        pdf.set_xy(pdf.l_margin, y + 9)

    def info_block(self, block):
        """Section title, then the pairs two by two, like a form."""
        pdf = self.pdf
        self.section_title(block.title, size=12)
        col_w = pdf.epw / 2
        key_w = 40
        for i in range(0, len(block.pairs), 2):
            row = block.pairs[i:i + 2]
            self.font(9.5)
            heights = [len(self.wrap(v, col_w - key_w - 3)) for _, v in row]
            h = max(heights) * self.LINE_H + 1.5
            self.need(h)
            y = pdf.get_y()
            for c, (key, value) in enumerate(row):
                x0 = c * col_w
                self.font(9.5, True, GREY)
                self.put(key, x0, y, key_w, self.LINE_H)
                self.font(9.5, False, BLACK)
                for n, line in enumerate(self.wrap(value, col_w - key_w - 3)):
                    self.put(line, x0 + key_w, y + n * self.LINE_H, col_w - key_w - 3,
                             self.LINE_H)
            pdf.set_xy(pdf.l_margin, y + h)

    def table_row(self, cells, widths, *, bold=False, fill=None, colors=None, size=9.5,
                  icon=None, icon_col=None, header=None):
        """One row; widths in reading order (mirrored in Arabic). Repeats the
        header after a page break."""
        pdf = self.pdf
        pad = 1.8
        self.font(size, bold)
        inner = [w - 2 * pad - (5 if i == icon_col else 0) for i, w in enumerate(widths)]
        wrapped = [self.wrap(c, inner[i]) for i, c in enumerate(cells)]
        h = max(len(w) for w in wrapped) * self.LINE_H + 2.6
        if pdf.get_y() + h > pdf.page_break_trigger:
            pdf.add_page()
            if header:
                header()
        y = pdf.get_y()
        x = 0.0
        for i, w in enumerate(widths):
            bx = self.x_for(x, w)
            if fill:
                pdf.set_fill_color(*fill)
                pdf.rect(bx, y, w, h, style="F")
            self.font(size, bold, (colors[i] if colors else BLACK))
            tx = x + pad
            if i == icon_col and icon:
                self.status_icon(icon, self.x_for(x + pad, 3.6), y + h / 2 - 1.8)
                tx += 5
            top = y + (h - len(wrapped[i]) * self.LINE_H) / 2
            for n, line in enumerate(wrapped[i]):
                self.put(line, tx, top + n * self.LINE_H, inner[i], self.LINE_H)
            x += w
        pdf.set_draw_color(*LINE)
        pdf.line(pdf.l_margin, y + h, pdf.w - pdf.r_margin, y + h)
        pdf.set_xy(pdf.l_margin, y + h)

    def status_icon(self, result: str, x: float, y: float, d: float = 3.6):
        pdf = self.pdf
        color = STATUS_COLORS.get(result, GREY)
        if result == SYS_NOT_SCANNED:
            pdf.set_draw_color(*color)
            pdf.ellipse(x, y, d, d, style="D")
            return
        pdf.set_fill_color(*color)
        pdf.ellipse(x, y, d, d, style="F")
        pdf.set_draw_color(255, 255, 255)
        pdf.set_line_width(0.45)
        cx, cy = x + d / 2, y + d / 2
        if result == SYS_OK:
            pdf.line(x + 0.8, cy, cx - 0.3, y + d - 0.9)
            pdf.line(cx - 0.3, y + d - 0.9, x + d - 0.7, y + 0.9)
        elif result in (SYS_FAULTS, SYS_ERROR):
            pdf.line(cx, y + 0.7, cx, cy + 0.4)
            pdf.line(cx, y + d - 1.0, cx, y + d - 0.75)
        else:
            pdf.line(x + 0.9, cy, x + d - 0.9, cy)
        pdf.set_line_width(0.2)

    def systems(self):
        r, pdf = self.r, self.pdf
        self.section_title(r.systems_title)
        if r.systems_note:
            self.text_block(r.systems_note, 10, color=GREY)
            return
        widths = [pdf.epw - 32 - 42, 32, 42]

        def header():
            self.table_row(r.systems_headers, widths, bold=True, fill=HEAD_FILL, size=9,
                           colors=[GREY] * 3)
        header()
        n = 0
        for line in r.systems:
            if line.kind == "section":
                self.table_row([line.name, "", ""], [pdf.epw, 0.001, 0.001], bold=True,
                               fill=TEAL_LIGHT, colors=[NAVY] * 3, header=header)
                n = 0
                continue
            grey = line.result in (SYS_NO_ANSWER, SYS_NOT_SCANNED)
            text_color = GREY if grey else BLACK
            status_color = STATUS_COLORS.get(line.result, BLACK)
            self.table_row([line.name, line.address, line.text], widths,
                           fill=ZEBRA if n % 2 else None, icon=line.result, icon_col=2,
                           colors=[text_color, GREY, status_color],
                           bold=False, header=header)
            n += 1

    def dtcs(self):
        r, pdf = self.r, self.pdf
        self.need(60)
        self.section_title(r.dtc_title)
        if r.dtc_note:
            self.text_block(r.dtc_note, 10, color=GREY)
        widths = [30, pdf.epw - 30 - 44, 44]
        for g in r.dtc_groups:
            self.need(22)
            pdf.ln(1.5)
            self.group_title(g)

            def header():
                self.table_row(r.dtc_headers, widths, bold=True, fill=HEAD_FILL, size=9,
                               colors=[GREY] * 3)
            header()
            for n, row in enumerate(g.rows):
                self.table_row([row.code, row.description, row.status], widths,
                               fill=ZEBRA if n % 2 else None,
                               colors=[NAVY, BLACK if row.known else GREY, BLACK],
                               header=header)

    def group_title(self, g):
        """'<system> (n DTCs)'. The name and the count are shaped apart:
        a Latin module name next to '(4' would otherwise pull the number into
        its left-to-right run in an Arabic line."""
        self.font(10.5, True, STATUS_COLORS[SYS_FAULTS])
        self.drawn.append(g.title)
        name, count = self.shape(g.system), self.shape(f"({g.count_text})")
        text = f"{count} {name}" if self.rtl else f"{name} {count}"
        self.pdf.cell(self.pdf.epw, 6.5, text, align=self.start,
                      new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def closing(self):
        r, pdf = self.r, self.pdf
        self.need(75)
        self.section_title(r.notes_title, size=12)
        if r.notes:
            self.text_block(r.notes, 10)
        else:                                   # ruled lines to write on
            pdf.set_draw_color(*LINE)
            for _ in range(3):
                pdf.ln(7)
                pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
        pdf.ln(6)
        label_w, line_w = 34, 70
        for label, value in r.sign_lines:
            self.need(10)
            y = pdf.get_y()
            self.font(10, False, GREY)
            # the lines sit on the end side, as signature lines do
            self.put(f"{label}:", pdf.epw - line_w - label_w - 2, y, label_w, 7, align=self.end)
            if value:
                self.font(10, False, BLACK)
                self.put(value, pdf.epw - line_w, y, line_w, 7)
            pdf.set_draw_color(*LINE)
            lx = self.x_for(pdf.epw - line_w, line_w)
            pdf.line(lx, y + 7, lx + line_w, y + 7)
            pdf.set_xy(pdf.l_margin, y + 10)
        pdf.ln(2)
        self.font(8.5, False, GREY)
        self.put(r.keep_note, 0, pdf.get_y(), pdf.epw, 5, align=self.end)
        pdf.ln(9)
        self.text_block(r.disclaimer, 8, color=GREY, h=4.2)

    # ------------------------------------------------------------ document
    def build(self):
        r, pdf = self.r, self.pdf
        pdf.add_page()
        self.text_block(r.title, 19, True, NAVY, h=11)
        for block in r.blocks:
            self.info_block(block)
        pdf.ln(2)
        self.systems()
        self.dtcs()
        self.closing()
        return pdf.page_no()

    def save(self, path: str) -> list[str]:
        self.build()
        tmp = f"{path}.tmp"
        self.pdf.output(tmp)
        os.replace(tmp, path)
        return self.drawn


def write_pdf(report: ReportData, path: str) -> list[str]:
    """Write the PDF and return every text line drawn (reading order).
    Drawn twice: first to count the pages for "Page n of N"."""
    try:
        total = PdfWriter(report).build()
        return PdfWriter(report, total).save(path)
    except ReportError:
        raise
    except OSError as e:
        raise ReportError(str(e)) from e
