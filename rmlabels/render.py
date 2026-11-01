"""Drawing for the Cards and Freeform tabs: layout (layout.py) + artwork files → PDF sheets and preview pictures.

Everything here touches pymupdf, so callers hold web.ENGINE. Sheets stay vector wherever the artwork is.
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

from . import layout
from .core import MM
from .inputs import art_to_pdf, open_source
from .layout import CardParams, Grid, SHEET_H, SHEET_W

PLAN_MARK = "rmlabels-plan"  # not core.SHEET_MARK: a plan sheet fed back in must not be mistaken for one of our 4-up sheets
INK = (0, 0, 0)


def R(x: float, y: float, w: float, h: float) -> pymupdf.Rect:
    """A rectangle given in mm, as points."""
    return pymupdf.Rect(x * MM, y * MM, (x + w) * MM, (y + h) * MM)


def new_sheet() -> tuple[pymupdf.Document, pymupdf.Page]:
    doc = pymupdf.open()
    return doc, doc.new_page(width=SHEET_W * MM, height=SHEET_H * MM)


def save_plan_sheet(doc: pymupdf.Document, dest: Path) -> Path:
    doc.set_metadata({"keywords": PLAN_MARK, "creator": "rmlabels"})
    doc.save(dest, garbage=3, deflate=True)
    return dest


# ── artwork ───────────────────────────────────────────────────────────────────
def open_art(path: str | Path) -> pymupdf.Document:
    """A stored artwork file as a document. Pictures keep their own shape (no trimming). Stored files keep the
    original extension, so the path (not any display name) says what it is."""
    path = Path(path)
    doc = open_source(path.name, path=path, image=art_to_pdf)[1]
    for page in doc:
        if page.rotation:
            page.remove_rotation()
    return doc


def designs_in(name: str, doc: pymupdf.Document) -> list[tuple[str, int, int | None]]:
    """(display name, front page, back page or None) for each card design in an uploaded file. A two-page PDF is
    one design (page 1 front, page 2 back); anything else is one front-only design per page."""
    stem = Path(name).stem
    if doc.page_count == 2:
        return [(stem, 0, 1)]
    if doc.page_count == 1:
        return [(stem, 0, None)]
    return [(f"{stem} p{i + 1}", i, None) for i in range(doc.page_count)]


def cover_clip(src: pymupdf.Rect, w: float, h: float) -> pymupdf.Rect:
    """The largest part of `src`, centred, that has the shape w:h. Showing it in a w×h box fills the box
    exactly with no stretching; what doesn't fit the shape is cropped off the edges."""
    want, have = w / h, src.width / src.height
    if have > want:
        cw = src.height * want
        x = src.x0 + (src.width - cw) / 2
        return pymupdf.Rect(x, src.y0, x + cw, src.y1)
    ch = src.width / want
    y = src.y0 + (src.height - ch) / 2
    return pymupdf.Rect(src.x0, y, src.x1, y + ch)


def draw_art(page: pymupdf.Page, box: pymupdf.Rect, art: pymupdf.Document, index: int, fit: str, rotate: int = 0):
    """Show page `index` of `art` in `box`: filling it (crop the overflow) or whole (white borders)."""
    src = art[index].rect
    if fit == "cover":
        page.show_pdf_page(box, art, index, clip=cover_clip(src, box.width, box.height), rotate=rotate, keep_proportion=False)
        return
    k = min(box.width / src.width, box.height / src.height)
    w, h = src.width * k, src.height * k
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    page.show_pdf_page(pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), art, index, rotate=rotate)


# ── cards ─────────────────────────────────────────────────────────────────────
def slot_boxes(g: Grid, side: str, flip: str, nudge=(0.0, 0.0)):
    """[(slot, x, y, art rotation)] where each card's trim rectangle sits on this side's page."""
    if side == "front":
        return [(s, s.x, s.y, 0) for s in g.slots]
    return [(s, *layout.back_position(s, flip, *nudge)) for s in g.slots]


def art_for(design: dict, side: str, shared_back: dict | None):
    """(path, page index, display name) of the artwork for this side of a design, or None if there is none."""
    if side == "front":
        return design["front_path"], design["front_index"], design["front_name"]
    if design.get("back_path"):
        return design["back_path"], design["back_index"] or 0, design["back_name"] or ""
    if shared_back:
        return shared_back["path"], shared_back.get("index", 0), shared_back.get("name", "")
    return None


def cards_sheet(p: CardParams, g: Grid, designs: list[dict], assigned: list[int], side: str,
                shared_back: dict | None = None, nudge=(0.0, 0.0)):
    """One A4 sheet of cards: (document, warnings). `assigned[i]` is the design in slot i (layout.assign).

    Each card's artwork is drawn a little past its trim line (half the gap) so the cut down the middle of a gap
    leaves colour right to the edge on both neighbours. Slots with no artwork are left blank, with a warning."""
    doc, page = new_sheet()
    opened: dict[str, pymupdf.Document] = {}
    warnings: list[str] = []
    try:
        # Marks and caption first: PyMuPDF text added *after* show_pdf_page loses its font reference, which strict PDF
        # readers (poppler, possibly CUPS filters) then refuse. They sit in the spare paper, so the order changes nothing visible.
        if p.marks:
            draw_marks(page, g, side)
        for slot, x, y, rot in slot_boxes(g, side, p.flip, nudge):
            if slot.index >= len(assigned):
                break
            found = art_for(designs[assigned[slot.index]], side, shared_back)
            if not found:
                continue
            path, index, label = found
            try:
                if path not in opened:
                    opened[path] = open_art(path)
                art = opened[path]
                if not 0 <= index < art.page_count:
                    raise ValueError("page missing")
                draw_art(page, R(x - g.bleed, y - g.bleed, slot.w + 2 * g.bleed, slot.h + 2 * g.bleed), art, index, p.fit, rot)
            except (ValueError, RuntimeError, OSError) as e:
                why = "the file is missing" if isinstance(e, OSError) else e
                msg = f"Couldn't read {label or Path(path).name}: {why}"
                if msg not in warnings:
                    warnings.append(msg)
    finally:
        for d in opened.values():
            d.close()
    return doc, warnings


def draw_marks(page: pymupdf.Page, g: Grid, side: str):
    """Cut ticks in the spare paper beside the block (fronts only: they sit in the waste, but keep the back clean),
    and a small caption saying which side this is, so a sheet can't go back in the wrong way up.

    Ticks are as long as the spare paper allows (up to 3 mm; there is only 7 mm above a UK 10-up block), kept clear
    of the artwork and never closer to the paper edge than the printer can print."""
    x0, x1, y0, y1 = g.cuts_x[0], g.cuts_x[-1], g.cuts_y[0], g.cuts_y[-1]
    gap, edge = g.bleed + 1.5, 3.0   # clear of the artwork; closest the printer can print to the paper edge

    shape = page.new_shape()
    if side == "front":
        top, bottom = y0 - gap - edge, SHEET_H - edge - (y1 + gap)
        left, right = x0 - gap - edge, SHEET_W - edge - (x1 + gap)
        for x in g.cuts_x:
            if top >= 1.0:
                shape.draw_line((x * MM, (y0 - gap - min(3.0, top)) * MM), (x * MM, (y0 - gap) * MM))
            if bottom >= 1.0:
                shape.draw_line((x * MM, (y1 + gap) * MM), (x * MM, (y1 + gap + min(3.0, bottom)) * MM))
        for y in g.cuts_y:
            if left >= 1.0:
                shape.draw_line(((x0 - gap - min(3.0, left)) * MM, y * MM), ((x0 - gap) * MM, y * MM))
            if right >= 1.0:
                shape.draw_line(((x1 + gap) * MM, y * MM), ((x1 + gap + min(3.0, right)) * MM, y * MM))
        shape.finish(color=INK, width=0.4)
    shape.commit()
    if y0 - g.bleed >= 5.5:   # room above the artwork for one line of 5 pt text, just right of the first cut tick
        page.insert_text(((x0 + 3) * MM, (y0 - g.bleed - 0.7) * MM), f"{side.upper()} · TOP EDGE",
                         fontsize=5, color=(0.35, 0.35, 0.35))


def registration_sheet(p: CardParams, g: Grid, side: str, nudge=(0.0, 0.0)):
    """Plain-paper test page: a small cross on every card corner. Print the front, turn the sheet over exactly as for
    a real run, print the back, then hold it to the light: where the crosses don't sit on each other is the error."""
    doc, page = new_sheet()
    shape = page.new_shape()
    for slot, x, y, _ in slot_boxes(g, side, p.flip, nudge):
        for cx, cy in ((x, y), (x + slot.w, y), (x, y + slot.h), (x + slot.w, y + slot.h)):
            shape.draw_line(((cx - 3) * MM, cy * MM), ((cx + 3) * MM, cy * MM))
            shape.draw_line((cx * MM, (cy - 3) * MM), (cx * MM, (cy + 3) * MM))
    shape.finish(color=INK, width=0.3)
    shape.commit()
    page.insert_text((6 * MM, 8 * MM), f"REGISTRATION TEST · {side.upper()} · plain paper only", fontsize=7)
    return doc


# ── preview ───────────────────────────────────────────────────────────────────
def preview_png(sheet: pymupdf.Document, g: Grid, p: CardParams, side: str, nudge=(0.0, 0.0), dpi: int = 60) -> bytes:
    """The sheet as a picture with the guides drawn on a copy: trim outlines, the cuts (front: numbered, red) and a
    3 mm safe zone inside each card. Nothing here is ever printed."""
    prev = pymupdf.open()
    prev.insert_pdf(sheet)
    page = prev[0]
    shape = page.new_shape()
    for slot, x, y, _ in slot_boxes(g, side, p.flip, nudge):
        shape.draw_rect(R(x, y, slot.w, slot.h))
    shape.finish(color=(0.5, 0.5, 0.5), width=0.5, dashes="[3] 0")
    safe = 3.0
    for slot, x, y, _ in slot_boxes(g, side, p.flip, nudge):
        if slot.w > 2 * safe and slot.h > 2 * safe:
            shape.draw_rect(R(x + safe, y + safe, slot.w - 2 * safe, slot.h - 2 * safe))
    shape.finish(color=(0.2, 0.5, 0.9), width=0.3, dashes="[1.5] 0")
    if side == "front":
        for cut in layout.cut_lines(g):
            if cut["axis"] == "vertical":
                shape.draw_line((cut["at"] * MM, 1 * MM), (cut["at"] * MM, (SHEET_H - 1) * MM))
            else:
                shape.draw_line((1 * MM, cut["at"] * MM), ((SHEET_W - 1) * MM, cut["at"] * MM))
        shape.finish(color=(0.85, 0.1, 0.1), width=0.4, dashes="[4 2] 0")
    shape.commit()
    if side == "front":
        for cut in layout.cut_lines(g):
            at = cut["at"] * MM
            pos = (at + 1, 9) if cut["axis"] == "vertical" else (3, at - 1)
            page.insert_text(pos, str(cut["n"]), fontsize=7, color=(0.85, 0.1, 0.1))
    png = page.get_pixmap(dpi=dpi).tobytes("png")
    prev.close()
    return png
