"""Geometry for the Cards and Freeform tabs. Pure maths: no PDFs, no files, so it is easy to test.

All lengths are millimetres from the sheet's top-left corner, y pointing down. The sheet is always A4.
Anything a person can type goes through number()/the *_from_form() functions, which raise PlanError with
a message fit to show them; nothing is silently clamped.
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass

SHEET_W, SHEET_H = 210.0, 297.0
EPS = 1e-6
MIN_MARGIN = 3.0  # the printer can't print closer to the paper edge than this (PPD: 8.4 pt)

CARD_SIZES = {  # key: (label, width, height) in mm, landscape
    "uk": ("UK / Europe 85 × 55 mm", 85.0, 55.0),
    "us": ("US / Canada 3.5 × 2 in", 88.9, 50.8),
    "jp": ("Japan 91 × 55 mm", 91.0, 55.0),
    "id1": ("ID-1 85.6 × 54 mm", 85.6, 54.0),
}


class PlanError(ValueError):
    """Something the user entered can't work. The message is shown to them as is."""


def number(value, name: str, lo: float, hi: float, default: float | None = None) -> float:
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is None:
            raise PlanError(f"{name} is needed.")
        return default
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):   # OverflowError: an integer too big for a float
        raise PlanError(f"{name} must be a number.") from None
    if not math.isfinite(n):
        raise PlanError(f"{name} must be a number.")
    if not lo - EPS <= n <= hi + EPS:
        raise PlanError(f"{name} must be between {lo:g} and {hi:g}.")
    return n


def whole(value, name: str, lo: int, hi: int, default: int = 0) -> int:
    return int(number(value, name, lo, hi, default))


# ── Cards ─────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class CardParams:
    size: str = "uk"          # key of CARD_SIZES, or "custom"
    card_w: float = 85.0      # used when size == "custom"
    card_h: float = 55.0
    gutter: float = 2.0       # gap between cards; the cut goes down its middle and the art runs into half of it
    margin: float = 3.0       # unused paper kept clear all round
    cols: int = 0             # 0 = as many as fit
    rows: int = 0
    count: int = 0            # 0 = every slot; otherwise only this many cards (reading order)
    flip: str = "long"        # how the paper is turned over for the back: long edge (like a page) or short
    fit: str = "cover"        # artwork that isn't the card's shape: cover (crop the overflow) or contain (white borders)
    marks: bool = True        # cut ticks and TOP/side caption in the spare paper

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "CardParams":
        """Stored settings → params. Unknown/invalid entries fall back to the defaults rather than failing a saved plan."""
        d = d or {}
        try:
            return cls.from_form({**{k: v for k, v in cls().to_dict().items()}, **d})
        except PlanError:
            return cls()

    @classmethod
    def from_form(cls, f) -> "CardParams":
        size = str(f.get("size") or "uk")
        if size != "custom" and size not in CARD_SIZES:
            raise PlanError("Pick one of the card sizes.")
        flip, fit = str(f.get("flip") or "long"), str(f.get("fit") or "cover")
        if flip not in ("long", "short") or fit not in ("cover", "contain"):
            raise PlanError("That option isn't one of the choices.")
        marks = f.get("marks")
        return cls(
            size=size,
            card_w=number(f.get("card_w"), "Card width", 20, 200, 85.0),
            card_h=number(f.get("card_h"), "Card height", 20, 200, 55.0),
            gutter=number(f.get("gutter"), "Gap between cards", 0, 20, 2.0),
            margin=number(f.get("margin"), "Margin", MIN_MARGIN, 50, MIN_MARGIN),
            cols=whole(f.get("cols"), "Cards across", 0, 20),
            rows=whole(f.get("rows"), "Cards down", 0, 20),
            count=whole(f.get("count"), "Cards per sheet", 0, 200),
            flip=flip, fit=fit,
            marks=marks not in (None, "", "0", "false", False),
        )

    @property
    def size_mm(self) -> tuple[float, float]:
        return (self.card_w, self.card_h) if self.size == "custom" else CARD_SIZES[self.size][1:]


@dataclass(frozen=True)
class Slot:
    index: int
    col: int
    row: int
    x: float   # the card's trim rectangle (where it will be cut)
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class Grid:
    cols: int
    rows: int
    card_w: float
    card_h: float
    gutter: float
    bleed: float                      # artwork runs this far past the trim on every side (half the gutter, at most 3 mm)
    slots: tuple[Slot, ...]
    cuts_x: tuple[float, ...]         # every vertical cut, left to right
    cuts_y: tuple[float, ...]
    max_cols: int
    max_rows: int

    @property
    def n_cuts(self) -> int:
        return len(self.cuts_x) + len(self.cuts_y)


def grid(p: CardParams) -> Grid:
    """Lay the cards out in a centred block, cards upright (never turned), gaps between them."""
    cw, ch = p.size_mm
    aw, ah = SHEET_W - 2 * p.margin, SHEET_H - 2 * p.margin
    max_cols = int((aw + p.gutter + EPS) // (cw + p.gutter))
    max_rows = int((ah + p.gutter + EPS) // (ch + p.gutter))
    if max_cols < 1 or max_rows < 1:
        raise PlanError(f"A {cw:g} × {ch:g} mm card doesn't fit on the sheet with a {p.margin:g} mm margin.")
    if p.cols > max_cols or p.rows > max_rows:
        raise PlanError(f"At most {max_cols} across and {max_rows} down fit at this size, gap and margin.")
    cols, rows = p.cols or max_cols, p.rows or max_rows
    n = min(p.count, cols * rows) if p.count else cols * rows
    block_w, block_h = cols * cw + (cols - 1) * p.gutter, rows * ch + (rows - 1) * p.gutter
    x0, y0 = (SHEET_W - block_w) / 2, (SHEET_H - block_h) / 2
    slots = tuple(Slot(i, i % cols, i // cols, x0 + (i % cols) * (cw + p.gutter), y0 + (i // cols) * (ch + p.gutter), cw, ch)
                  for i in range(n))
    used_cols, used_rows = min(cols, n), -(-n // cols)
    # outer cuts trim the spare paper off at the card edge; inner cuts go down the middle of each gap
    cuts_x = (x0, *(x0 + k * (cw + p.gutter) - p.gutter / 2 for k in range(1, used_cols)),
              x0 + used_cols * cw + (used_cols - 1) * p.gutter)
    cuts_y = (y0, *(y0 + k * (ch + p.gutter) - p.gutter / 2 for k in range(1, used_rows)),
              y0 + used_rows * ch + (used_rows - 1) * p.gutter)
    return Grid(cols, rows, cw, ch, p.gutter, min(p.gutter / 2, 3.0), slots, cuts_x, cuts_y, max_cols, max_rows)


def assign(copies: list[int], n_slots: int) -> list[int]:
    """Which design goes in every slot, in reading order.

    A design with copies > 0 takes exactly that many slots. Designs set to 0 ("auto") share what is left evenly.
    If every design has a fixed count and slots remain, the first design repeats to fill them. Extra copies beyond
    the sheet are dropped."""
    if not copies or n_slots <= 0:
        return []
    counts = [max(0, c) for c in copies]
    left = max(0, n_slots - sum(counts))
    autos = [i for i, c in enumerate(counts) if c == 0]
    if autos:
        for k, i in enumerate(autos):
            counts[i] = left // len(autos) + (1 if k < left % len(autos) else 0)
    else:
        counts[0] += left
    out = [i for i, c in enumerate(counts) for _ in range(c)]
    return out[:n_slots]


def back_position(slot: Slot, flip: str, dx: float = 0.0, dy: float = 0.0) -> tuple[float, float, int]:
    """Where the card behind `slot` sits on the back page, and how far its artwork is turned (0 or 180).

    The back is printed as a second job after the user turns the sheet over by hand and loads it with the same
    top edge leading. Turning over the long edge (like a page of a book) mirrors left and right and leaves the
    artwork upright; turning over the short edge mirrors top and bottom and needs the artwork turned 180°.
    dx/dy nudge the whole back page (printer feed registration): positive = right / down."""
    if flip == "long":
        return SHEET_W - slot.x - slot.w + dx, slot.y + dy, 0
    if flip == "short":
        return slot.x + dx, SHEET_H - slot.y - slot.h + dy, 180
    raise PlanError("That isn't a way of turning the paper over.")


def cut_lines(g: Grid) -> list[dict]:
    """The guillotine cuts in the order to make them: all the vertical ones, then the horizontal ones. Each says
    where to cut, measured from the sheet's left (vertical) or top (horizontal) edge."""
    return ([{"n": i + 1, "axis": "vertical", "at": round(x, 1)} for i, x in enumerate(g.cuts_x)]
            + [{"n": len(g.cuts_x) + i + 1, "axis": "horizontal", "at": round(y, 1)} for i, y in enumerate(g.cuts_y)])


# ── Freeform ──────────────────────────────────────────────────────────────────
FREE_SNAPS = (0.0, 0.5, 1.0, 5.0, 10.0)   # mm; 0 = no snapping
MAX_ITEMS = 200
MAX_LAYOUT_BYTES = 256 * 1024             # enforced by the web layer before it parses
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")


@dataclass(frozen=True)
class FreeItem:
    id: str
    design: int | None        # None = an empty placeholder box: positions a template, never printed
    side: str                 # "front" or "back"
    x: float                  # the unrotated box, mm from the sheet's top-left
    y: float
    w: float
    h: float
    rot: float                # degrees clockwise about the box centre, [0, 360)
    crop: tuple[float, float, float, float]   # l, t, r, b as fractions of the art page
    border_w: float
    border_color: str
    z: int                    # draw order is (z, list order)


@dataclass(frozen=True)
class FreeLayout:
    margins: tuple[float, float, float, float]   # t, r, b, l: where the editor says "keep clear", not a hard limit
    snap: float
    flip: str
    marks: bool
    items: tuple[FreeItem, ...]
    grow: bool = False    # filling a box with smaller artwork enlarges it to fit (the editor's choice; never changes a print)

    @classmethod
    def default(cls) -> FreeLayout:
        return cls(margins=(5.0, 5.0, 5.0, 5.0), snap=1.0, flip="long", marks=False, items=())

    def to_dict(self) -> dict:
        t, r, b, l = self.margins
        return {"v": 1, "margins": {"t": t, "r": r, "b": b, "l": l}, "snap": self.snap, "flip": self.flip,
                "marks": self.marks, "grow": self.grow,
                "items": [{"id": i.id, "design": i.design, "side": i.side, "x": i.x, "y": i.y, "w": i.w, "h": i.h,
                           "rot": i.rot, "crop": dict(zip("ltrb", i.crop)),
                           "border": {"w": i.border_w, "color": i.border_color}, "z": i.z} for i in self.items]}

    @classmethod
    def from_dict(cls, d: dict, design_ids: set[int] | None = None) -> FreeLayout:
        """Check a layout that arrived as JSON. Raises PlanError (never anything else) for any bad input;
        out-of-range values are rejected, not clamped. design_ids=None skips the check that designs exist."""
        d = _obj(d, "The layout")
        if d.get("v") != 1:
            raise PlanError("This layout is from a version of rmlabels this one doesn't understand.")
        m = _obj(d.get("margins"), "The margins")
        margins = tuple(_num(m.get(k), f"The {name} margin", MIN_MARGIN, 50.0)
                        for k, name in (("t", "top"), ("r", "right"), ("b", "bottom"), ("l", "left")))
        snap = _num(d.get("snap"), "Snap", 0.0, 10.0)
        if snap not in FREE_SNAPS:
            raise PlanError("Snap must be off, 0.5, 1, 5 or 10 mm.")
        flip = d.get("flip")
        if flip not in ("long", "short"):
            raise PlanError("That isn't a way of turning the paper over.")
        marks = d.get("marks")
        if not isinstance(marks, bool):
            raise PlanError("Marks must be on or off.")
        grow = d.get("grow", False)   # optional: layouts and templates saved before it existed don't have it
        if not isinstance(grow, bool):
            raise PlanError("Enlarging smaller artwork must be on or off.")
        raw = d.get("items")
        if not isinstance(raw, list):
            raise PlanError("The layout has no list of items.")
        if len(raw) > MAX_ITEMS:
            raise PlanError(f"A layout can have at most {MAX_ITEMS} items.")
        items, seen = [], set()
        for n, r in enumerate(raw, 1):
            item = _free_item(r, n, design_ids)
            if item.id in seen:
                raise PlanError(f"Item {item.id}: another item has the same id.")
            seen.add(item.id)
            items.append(item)
        return cls(margins=margins, snap=snap, flip=flip, marks=marks, items=tuple(items), grow=grow)


def _obj(v, what: str) -> dict:
    if not isinstance(v, dict):
        raise PlanError(f"{what} isn't valid.")
    return v


def _num(v, name: str, lo: float, hi: float) -> float:
    # JSON numbers only: number() would also take "12" and True, which means a client bug rather than a typed value
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise PlanError(f"{name} must be a number.")
    return number(v, name, lo, hi)


def _free_item(r, n: int, design_ids: set[int] | None) -> FreeItem:
    r = _obj(r, f"Item {n}")
    iid = r.get("id")
    if not isinstance(iid, str) or not _ID_RE.fullmatch(iid):
        raise PlanError(f"Item {n}: the id must be 1 to 32 letters, numbers, - or _.")
    p = f"Item {iid}: "
    design = r.get("design", ...)
    if design is ...:
        raise PlanError(p + "design is needed.")
    if design is not None:
        if isinstance(design, bool) or not isinstance(design, int):
            raise PlanError(p + "design must be a design number.")
        if design_ids is not None and design not in design_ids:
            raise PlanError(p + "that design isn't in this plan.")
    side = r.get("side")
    if side not in ("front", "back"):
        raise PlanError(p + "side must be front or back.")
    x, y = _num(r.get("x"), p + "x", -600.0, 600.0), _num(r.get("y"), p + "y", -600.0, 600.0)
    w, h = _num(r.get("w"), p + "width", 2.0, 600.0), _num(r.get("h"), p + "height", 2.0, 600.0)
    rot = _num(r.get("rot", 0), p + "rotation", -36000.0, 36000.0) % 360.0
    c = _obj(r.get("crop", {}), p + "crop")
    crop = tuple(_num(c.get(k, 0), p + f"crop {name}", 0.0, 0.9)
                 for k, name in (("l", "left"), ("t", "top"), ("r", "right"), ("b", "bottom")))
    if crop[0] + crop[2] > 0.9 + EPS or crop[1] + crop[3] > 0.9 + EPS:
        raise PlanError(p + "crop must leave at least 10% of the art showing.")
    b = _obj(r.get("border", {}), p + "border")
    border_w = _num(b.get("w", 0), p + "border width", 0.0, 10.0)
    color = b.get("color", "#000000")
    if not isinstance(color, str) or not _COLOR_RE.fullmatch(color):
        raise PlanError(p + "border colour must look like #rrggbb.")
    z = r.get("z", 0)
    if isinstance(z, bool) or not isinstance(z, int) or abs(z) > 100000:
        raise PlanError(p + "z must be a whole number.")
    return FreeItem(id=iid, design=design, side=side, x=x, y=y, w=w, h=h, rot=rot, crop=crop,
                    border_w=border_w, border_color=color.lower(), z=z)


def rotated_bbox(x: float, y: float, w: float, h: float, rot: float) -> tuple[float, float, float, float]:
    """The box that holds (x, y, w, h) once turned `rot`° about its own centre: (x0, y0, x1, y1)."""
    if rot % 90 == 0:   # exact at the right angles, so 90° swaps width and height with no float dust
        c, s = (1.0, 0.0, -1.0, 0.0)[int(rot // 90) % 4], (0.0, 1.0, 0.0, -1.0)[int(rot // 90) % 4]
    else:
        c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    hw, hh = (abs(w * c) + abs(h * s)) / 2, (abs(w * s) + abs(h * c)) / 2
    cx, cy = x + w / 2, y + h / 2
    return cx - hw, cy - hh, cx + hw, cy + hh


def crop_clip(page_w: float, page_h: float, crop: tuple) -> tuple[float, float, float, float]:
    """The part of an art page that is left after cropping l, t, r, b (fractions), in the page's own units."""
    l, t, r, b = crop
    return page_w * l, page_h * t, page_w - page_w * r, page_h - page_h * b


def free_warnings(lay: FreeLayout, names: dict[int, str]) -> list[str]:
    """Things worth knowing before printing, worst case only: one line per item, then a count of empty boxes."""
    mt, mr, mb, ml = lay.margins
    out, empty = [], 0
    for it in lay.items:
        name = "An empty box" if it.design is None else names.get(it.design, f"Design {it.design}")
        empty += it.design is None
        x0, y0, x1, y1 = rotated_bbox(it.x, it.y, it.w, it.h, it.rot)
        if (x0 < MIN_MARGIN - EPS or y0 < MIN_MARGIN - EPS
                or x1 > SHEET_W - MIN_MARGIN + EPS or y1 > SHEET_H - MIN_MARGIN + EPS):
            out.append(f"{name} will be cut off: the printer can't print within {MIN_MARGIN:g} mm of the paper's edge.")
        elif x0 < ml - EPS or y0 < mt - EPS or x1 > SHEET_W - mr + EPS or y1 > SHEET_H - mb + EPS:
            out.append(f"{name} goes past the margins.")
    if empty:
        out.append(f"{empty} empty box(es) won't print.")
    return out
