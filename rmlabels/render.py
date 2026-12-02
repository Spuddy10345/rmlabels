"""Drawing for the Cards and Freeform tabs: layout (layout.py) + artwork files → PDF sheets and preview pictures.

Everything here touches pymupdf, so callers hold web.ENGINE. Sheets stay vector wherever the artwork is.
"""
from __future__ import annotations

from pathlib import Path

import math
import pymupdf

from . import layout
from .core import MM
from .inputs import art_to_pdf, open_source
from .layout import CardParams, FreeItem, FreeLayout, Grid, MIN_MARGIN, SHEET_H, SHEET_W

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


# ── freeform ──────────────────────────────────────────────────────────────────
def place_art(page: pymupdf.Page, art: pymupdf.Document, index: int, item: FreeItem, dx: float = 0.0, dy: float = 0.0):
    """Draw one item's art: cropped, then cover-fit into its w×h box, turned item.rot degrees clockwise about the box's
    centre, and shifted (dx, dy) mm. The target is the turned box's bounding rectangle: PyMuPDF turns the art
    counter-clockwise, so rotate=-rot, and keep_proportion makes the turned art fill that rectangle exactly."""
    src = art[index].rect
    clip = cover_clip(pymupdf.Rect(layout.crop_clip(src.width, src.height, item.crop)), item.w, item.h)
    x0, y0, x1, y1 = layout.rotated_bbox(item.x + dx, item.y + dy, item.w, item.h, item.rot)
    page.show_pdf_page(R(x0, y0, x1 - x0, y1 - y0), art, index, clip=clip, rotate=-item.rot, keep_proportion=True)


def _corners(item: FreeItem, dx: float = 0.0, dy: float = 0.0) -> list[tuple[float, float]]:
    """The item's four corners in points, turned clockwise about its centre (y is down, so clockwise is the usual sine/cosine)."""
    cx, cy = item.x + dx + item.w / 2, item.y + dy + item.h / 2
    c, s = math.cos(math.radians(item.rot)), math.sin(math.radians(item.rot))
    return [((cx + u * c - v * s) * MM, (cy + u * s + v * c) * MM)
            for u, v in ((-item.w / 2, -item.h / 2), (item.w / 2, -item.h / 2), (item.w / 2, item.h / 2), (-item.w / 2, item.h / 2))]


def _free_marks(page: pymupdf.Page, items: list[FreeItem]):
    """Cut ticks at each item's rotated bounding box: at every corner, two straight ticks continue the box's edge lines
    outward, starting 1 mm from the corner and running 3 mm. Whatever would come within MIN_MARGIN of the paper's edge
    (where the printer can't print) is left off. Paths only: no text, see cards_sheet."""
    gap, length, lo_x, hi_x, lo_y, hi_y = 1.0, 3.0, MIN_MARGIN, SHEET_W - MIN_MARGIN, MIN_MARGIN, SHEET_H - MIN_MARGIN
    shape = page.new_shape()
    for it in items:
        x0, y0, x1, y1 = layout.rotated_bbox(it.x, it.y, it.w, it.h, it.rot)
        for cx, sx in ((x0, -1), (x1, 1)):
            for cy, sy in ((y0, -1), (y1, 1)):
                a, b = sorted((cx + sx * gap, cx + sx * (gap + length)))     # the tick along the horizontal edge line
                a, b = max(a, lo_x), min(b, hi_x)
                if a < b and lo_y <= cy <= hi_y:
                    shape.draw_line((a * MM, cy * MM), (b * MM, cy * MM))
                a, b = sorted((cy + sy * gap, cy + sy * (gap + length)))     # the tick along the vertical edge line
                a, b = max(a, lo_y), min(b, hi_y)
                if a < b and lo_x <= cx <= hi_x:
                    shape.draw_line((cx * MM, a * MM), (cx * MM, b * MM))
    shape.finish(color=INK, width=0.25)
    shape.commit()


def _hex_rgb(colour: str) -> tuple[float, float, float]:
    return tuple(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))


def free_sheet(lay: FreeLayout, designs: dict[int, dict], side: str, nudge=(0.0, 0.0)):
    """One A4 sheet of a Freeform layout: (document, warnings). `designs` maps a design id to its plan_designs row.

    Only this side's items are drawn, in (z, list order), each followed by its outline. Empty placeholder boxes print
    nothing. Art that can't be read leaves its box blank, with a warning. `nudge` (mm) moves the back only."""
    doc, page = new_sheet()
    dx, dy = nudge if side == "back" else (0.0, 0.0)
    items = sorted((i for i in lay.items if i.side == side and i.design is not None), key=lambda i: i.z)   # stable: list order within a z
    opened: dict[str, pymupdf.Document] = {}
    warnings: list[str] = []
    try:
        if lay.marks and side == "front":   # first: see cards_sheet for why nothing is added to a page after its artwork
            _free_marks(page, items)
        for it in items:
            row = designs.get(it.design)
            label = (row or {}).get("name") or (row or {}).get("front_name") or f"Design {it.design}"
            try:
                if row is None:
                    raise ValueError("the design is no longer in this plan")
                path, index = row["front_path"], row["front_index"]
                if path not in opened:
                    opened[path] = open_art(path)
                art = opened[path]
                if not 0 <= index < art.page_count:
                    raise ValueError("page missing")
                place_art(page, art, index, it, dx, dy)
            except (ValueError, RuntimeError, OSError) as e:
                why = "the file is missing" if isinstance(e, OSError) else e
                msg = f"Couldn't read {label}: {why}"
                if msg not in warnings:
                    warnings.append(msg)
            if it.border_w > 0:
                shape = page.new_shape()
                shape.draw_polyline(_corners(it, dx, dy))
                shape.finish(color=_hex_rgb(it.border_color), width=it.border_w * MM, closePath=True, lineJoin=0)
                shape.commit()
    finally:
        for d in opened.values():
            d.close()
    return doc, warnings


def free_preview_png(sheet: pymupdf.Document, lay: FreeLayout, side: str, dpi: int = 60) -> bytes:
    """The sheet as a picture with the guides drawn on a copy: the margins (blue), the printer's 3 mm limit (red) and
    the empty placeholder boxes (grey, turned as placed). Nothing here is ever printed."""
    prev = pymupdf.open()
    prev.insert_pdf(sheet)
    page = prev[0]
    shape = page.new_shape()
    for it in lay.items:
        if it.side == side and it.design is None:
            shape.draw_polyline(_corners(it))
            shape.finish(color=(0.5, 0.5, 0.5), width=0.6, dashes="[3] 0", closePath=True)   # one finish each: it closes only the last subpath
    mt, mr, mb, ml = lay.margins
    shape.draw_rect(R(ml, mt, SHEET_W - ml - mr, SHEET_H - mt - mb))
    shape.finish(color=(0.2, 0.5, 0.9), width=0.4, dashes="[3] 0")
    shape.draw_rect(R(MIN_MARGIN, MIN_MARGIN, SHEET_W - 2 * MIN_MARGIN, SHEET_H - 2 * MIN_MARGIN))
    shape.finish(color=(0.85, 0.1, 0.1), width=0.4, dashes="[4 2] 0")
    shape.commit()
    png = page.get_pixmap(dpi=dpi).tobytes("png")
    prev.close()
    return png
