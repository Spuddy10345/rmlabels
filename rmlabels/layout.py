"""Geometry for the Cards and Freeform tabs. Pure maths: no PDFs, no files, so it is easy to test.

All lengths are millimetres from the sheet's top-left corner, y pointing down. The sheet is always A4.
Anything a person can type goes through number()/the *_from_form() functions, which raise PlanError with
a message fit to show them; nothing is silently clamped.
"""
from __future__ import annotations

import math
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
    except (TypeError, ValueError):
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
