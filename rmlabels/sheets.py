"""Pre-arranged sheets: a page that already holds several cards (cut lines, white gaps between them, or the same
picture placed again and again). Finds the grid, splits it into one card per page and pairs each card with its back.

Pure: pymupdf + numpy, no web. Callers hold web.ENGINE. Positions are PDF points unless a name says mm.

How a grid is found (`detect`): every signal gives candidate cut positions on each axis (vector lines, lines in the
rendered page, white gaps, repeated pictures). A regular lattice is fitted to them, then grown outwards cell by cell
while there is artwork. It is only believed if it passes guards that keep ordinary single designs, flyers, invoices
and shipping labels whole: card-sized cells, at least two with artwork, and either cut lines with nothing between
them, a gap lattice of 4 or more similar cells, or cells that repeat.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .core import MM
from .layout import CARD_SIZES, MIN_MARGIN, SHEET_H, SHEET_W, CardParams

DPI = 100                      # least analysis resolution: a 0.25 mm pixel, plenty for cut lines on an A4 page
ANALYSIS_PX = 1400             # ...and for smaller pages, at least this many pixels on the long side
MAX_PX = 1600                  # cap on the long side, for poster-sized pages
INK = 200                      # grey level below which a pixel would print (as core.DARK)
MIN_CELL, MAX_CELL = 25 * MM, 150 * MM
MIN_PAGE_LONG = 120 * MM       # a page smaller than this is a card, never a sheet of them
SPLIT_MARK = "rmlabels-cards-split"
LAYOUTS = ("long", "short", "same")   # how the source file's back page was laid out (see pair_cell)
SHIFT = 3                      # pixels two scanned cells may be out of line by and still be compared as the same card
SAME_CARD = 0.0005             # ...if fewer than this share of their pixels then differ at all
FULL_BLEED = 0.9               # a back whose artwork covers this much of its cell is cut at the cell, not re-centred


@dataclass(frozen=True)
class SheetGrid:
    xs: tuple[float, ...]      # vertical cuts, left to right, outer edges included
    ys: tuple[float, ...]
    source: str                # lines | gutters | objects | manual
    filled: tuple[int, ...] = field(default=())   # reading-order cells that hold artwork (empty = all)

    @property
    def cols(self) -> int:
        return len(self.xs) - 1

    @property
    def rows(self) -> int:
        return len(self.ys) - 1

    @property
    def n(self) -> int:
        return len(self.filled) if self.filled else self.cols * self.rows

    def cell(self, i: int) -> pymupdf.Rect:
        r, c = divmod(i, self.cols)
        return pymupdf.Rect(self.xs[c], self.ys[r], self.xs[c + 1], self.ys[r + 1])

    @property
    def cell_mm(self) -> tuple[float, float]:
        """The typical card size (median cell), mm."""
        w = sorted(b - a for a, b in zip(self.xs, self.xs[1:]))
        h = sorted(b - a for a, b in zip(self.ys, self.ys[1:]))
        return w[len(w) // 2] / MM, h[len(h) // 2] / MM

    def edges_mm(self) -> tuple[float, float, float, float]:
        """The block's left, top, right and bottom, mm from the page's top-left corner (the manual form's fields)."""
        return self.xs[0] / MM, self.ys[0] / MM, self.xs[-1] / MM, self.ys[-1] / MM


# ── looking at the page ───────────────────────────────────────────────────────
@dataclass
class View:
    """A page rendered grey for analysis, and how to get between its pixels and points."""
    gray: np.ndarray           # uint8, rows × cols
    scale: float               # points per pixel
    rect: pymupdf.Rect
    page: pymupdf.Page | None = None
    angle: float = 0.0         # degrees a scan was turned to straighten it (see straightened)

    @property
    def ink(self) -> np.ndarray:
        if not hasattr(self, "_ink"):
            self._ink = self.gray < INK
        return self._ink

    def px(self, pt: float) -> int:
        return int(round(pt / self.scale))

    def crop(self, r: pymupdf.Rect, inset: float = 0.0) -> np.ndarray:
        h, w = self.gray.shape
        x0, x1 = max(0, self.px(r.x0 + inset)), min(w, self.px(r.x1 - inset))
        y0, y1 = max(0, self.px(r.y0 + inset)), min(h, self.px(r.y1 - inset))
        return self.gray[y0:max(y0, y1), x0:max(x0, x1)]

    def ink_share(self, r: pymupdf.Rect, inset: float = 0.0) -> float:
        a = self.crop(r, inset)
        return float((a < INK).mean()) if a.size else 0.0


def view(page: pymupdf.Page, dpi: int | None = None) -> View:
    """The page in grey at about ANALYSIS_PX on its long side, whatever its size: a picture becomes a page at an
    assumed 300 dpi, so a 150 dpi scan of an A4 sheet arrives as an A6 page whose cut lines are hair-thin."""
    long_in = max(page.rect.width, page.rect.height) / 72
    dpi = dpi or max(DPI, min(200, int(ANALYSIS_PX / long_in)))
    dpi = max(20, min(dpi, int(MAX_PX / long_in)))
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width].copy()
    angle = 0.0
    if _is_scan(page):
        angle = skew(gray)
        if abs(angle) >= 0.05:
            gray = np.asarray(Image.fromarray(gray).rotate(angle, resample=Image.BILINEAR, fillcolor=255))
        else:
            angle = 0.0
    return View(gray, page.rect.width / pix.width, page.rect, page, angle)


def straightened(src: pymupdf.Document, index: int, angle: float) -> tuple[pymupdf.Document, int]:
    """(document, page) to cut cards from: the page itself, or for a crooked scan a copy turned straight (at the
    scan's own resolution), so cuts found on the straightened view land in the same places."""
    if not angle:
        return src, index
    page = src[index]
    info = page.get_image_info()[0]
    dpi = max(72, min(600, int(info["width"] / (pymupdf.Rect(info["bbox"]).width / 72))))
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).rotate(angle, resample=Image.BICUBIC, fillcolor="white")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    out = pymupdf.open()
    out.new_page(width=page.rect.width, height=page.rect.height).insert_image(page.rect, stream=buf.getvalue())
    return out, 0


def _is_scan(page: pymupdf.Page) -> bool:
    """A page that is just one picture (a scan or photo), the only kind that can be crooked."""
    infos = page.get_image_info()
    return (len(infos) == 1 and pymupdf.Rect(infos[0]["bbox"]).get_area() >= 0.8 * page.rect.get_area()
            and not page.get_text().strip())


def skew(gray: np.ndarray, limit: float = 2.0) -> float:
    """How many degrees a scan is turned (anticlockwise positive, as PIL rotates), found as the angle at which the
    ink lines up best into rows and columns (the projections are sharpest)."""
    small = Image.fromarray(((gray < INK) * 255).astype(np.uint8))
    k = 500 / max(small.size)
    if k < 1:
        small = small.resize((max(1, int(small.width * k)), max(1, int(small.height * k))), Image.BOX)
    best, best_a = -1.0, 0.0
    for a in np.arange(-limit, limit + 1e-9, 0.1):
        r = np.asarray(small.rotate(a, resample=Image.BILINEAR, fillcolor=0), dtype=np.float32)
        score = float(r.sum(axis=1).var() + r.sum(axis=0).var())
        if score > best:
            best, best_a = score, float(a)
    return best_a


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """[start, end) of every run of True."""
    d = np.diff(np.concatenate(([0], flags.astype(np.int8), [0])))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def content_extent(v: View) -> pymupdf.Rect | None:
    """Where the ink is, ignoring specks (scanner noise)."""
    ink = v.ink
    cols = ink.sum(axis=0) > max(1, 0.002 * ink.shape[0])
    rows = ink.sum(axis=1) > max(1, 0.002 * ink.shape[1])
    if not cols.any() or not rows.any():
        return None
    xs, ys = np.flatnonzero(cols), np.flatnonzero(rows)
    s = v.scale
    return pymupdf.Rect(xs[0] * s, ys[0] * s, (xs[-1] + 1) * s, (ys[-1] + 1) * s)


# ── candidate cut positions ───────────────────────────────────────────────────
def raster_lines(v: View, ext: pymupdf.Rect, axis: str) -> list[float]:
    """Cut lines drawn in the rendered page (solid or dashed, vector or inside a picture): narrow columns (or rows)
    much darker than their surroundings whose ink runs along most of the artwork with no break over 10 mm. The long-break
    test is what keeps QR codes and text columns out: they stop at every gap between cards."""
    ink = v.ink if axis == "x" else v.ink.T
    lo, hi = (ext.y0, ext.y1) if axis == "x" else (ext.x0, ext.x1)
    a, b = v.px(lo), v.px(hi)
    band = ink[a:b]
    if band.shape[0] < 10:
        return []
    frac = band.mean(axis=0)
    near = max(2, v.px(2 * MM))
    narrow = max(2, v.px(1.5 * MM))
    # lighter on both sides (the edge of a dark block is darker than one side only)
    gap = max(1, v.px(0.75 * MM))
    cs = np.concatenate(([0.0], np.cumsum(frac)))
    n = len(frac)
    idx = np.arange(n)
    l0, l1 = np.clip(idx - near, 0, n), np.clip(idx - gap, 0, n)
    r0, r1 = np.clip(idx + gap + 1, 0, n), np.clip(idx + near + 1, 0, n)
    left = np.where(l1 > l0, (cs[l1] - cs[l0]) / np.maximum(l1 - l0, 1), 0.0)
    right = np.where(r1 > r0, (cs[r1] - cs[r0]) / np.maximum(r1 - r0, 1), 0.0)
    peak = (frac >= 0.25) & (frac - left >= 0.15) & (frac - right >= 0.15)
    out = []
    max_gap, need = v.px(10 * MM), 0.6 * band.shape[0]
    for s, e in _runs(peak):
        if e - s > narrow:
            continue
        line = band[:, s:e].any(axis=1)
        on = np.flatnonzero(line)
        if not on.size:
            continue
        # longest stretch whose breaks are all shorter than max_gap
        gaps = np.flatnonzero(np.diff(on) > max_gap)
        starts = np.concatenate(([on[0]], on[gaps + 1]))
        ends = np.concatenate((on[gaps], [on[-1]]))
        if (ends - starts).max() >= need:
            w = frac[s:e]
            out.append(float((np.arange(s, e) * w).sum() / w.sum() + 0.5) * v.scale)
    return out


def vector_lines(page: pymupdf.Page, ext: pymupdf.Rect, axis: str) -> list[float]:
    """Stroked axis-aligned lines (and the edges of thin rectangles) that run along most of the artwork, dashed
    segments on the same line added together; and pairs of short crop ticks at the same position."""
    long_: dict[float, float] = {}
    ticks: dict[float, int] = {}
    span = ext.height if axis == "x" else ext.width
    for d in page.get_drawings():
        if d.get("color") is None:
            continue
        for it in d["items"]:
            if it[0] == "l":
                p, q = it[1], it[2]
                segs = [(p, q)]
            elif it[0] == "re":
                r = it[1]
                segs = [(r.tl, r.bl), (r.tr, r.br), (r.tl, r.tr), (r.bl, r.br)]
            else:
                continue
            for p, q in segs:
                if axis == "x" and abs(p.x - q.x) < 0.5 and abs(p.y - q.y) > 0.5:
                    pos, ln = (p.x + q.x) / 2, abs(p.y - q.y)
                elif axis == "y" and abs(p.y - q.y) < 0.5 and abs(p.x - q.x) > 0.5:
                    pos, ln = (p.y + q.y) / 2, abs(p.x - q.x)
                else:
                    continue
                key = round(pos * 2) / 2
                long_[key] = long_.get(key, 0.0) + ln
                if 2 * MM <= ln <= 20 * MM:
                    ticks[key] = ticks.get(key, 0) + 1
    out = [k for k, ln in long_.items() if ln >= 0.5 * span]
    out += [k for k, n in ticks.items() if n >= 2 and k not in out]
    return out


def gutters(v: View, ext: pymupdf.Rect, axis: str) -> list[float]:
    """The middle of every white band at least 2 mm wide between pieces of artwork."""
    ink = v.ink if axis == "x" else v.ink.T
    lo, hi = (ext.y0, ext.y1) if axis == "x" else (ext.x0, ext.x1)
    band = ink[v.px(lo):v.px(hi)]
    if not band.size:
        return []
    blank = band.sum(axis=0) <= max(0, int(0.002 * band.shape[0]))
    a, b = (ext.x0, ext.x1) if axis == "x" else (ext.y0, ext.y1)
    out, widths = [], []
    for s, e in _runs(blank):
        s_pt, e_pt = s * v.scale, e * v.scale
        if e - s >= v.px(2 * MM) and s_pt > a + 1 and e_pt < b - 1:
            out.append((s_pt + e_pt) / 2)
            widths.append(e_pt - s_pt)
    v.__dict__.setdefault("_gutter_w", {})[axis] = dict(zip(out, widths))
    return out


def repeated_objects(page: pymupdf.Page, axis: str) -> list[float]:
    """Cut positions implied by the same picture placed several times side by side without overlapping: the middle
    of the gap between neighbours (their shared edge if they touch) and the outer edges."""
    by_xref: dict[int, list[pymupdf.Rect]] = {}
    for info in page.get_image_info(xrefs=True):
        if info.get("xref"):
            by_xref.setdefault(info["xref"], []).append(pymupdf.Rect(info["bbox"]))
    best: list[pymupdf.Rect] = max(by_xref.values(), key=len, default=[])
    if len(best) < 2:
        return []
    lo = sorted({round(r.x0 if axis == "x" else r.y0, 1) for r in best})
    size = best[0].width if axis == "x" else best[0].height
    if len(lo) < 2:
        return []
    pitch = lo[1] - lo[0]
    gap = pitch - size
    if gap < -1 or any(abs((r.width if axis == "x" else r.height) - size) > 1 for r in best):
        return []    # overlapping or mixed sizes: the pictures don't say where the cuts are
    return [x - gap / 2 for x in lo] + [lo[-1] + size + gap / 2]


# ── fitting a grid ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Lattice:
    """Evenly spaced cuts on one axis: offset + k × pitch for the k that were seen (pitch None: one cut only)."""
    offset: float
    pitch: float | None
    inliers: tuple[float, ...]
    outliers: int
    score: float


def fit_axis(cands: list[float], tol: float, keep: int = 4) -> list[Lattice]:
    """The regular spacings that best explain the candidates, best first. Lattice lines between the first and last
    inlier that no candidate supports count against a spacing, so half the real pitch doesn't win; candidates it
    leaves unexplained count against it too. Each single candidate is also offered on its own (one cut, two cells),
    after the spacings."""
    c = sorted(set(round(x, 1) for x in cands))
    found: dict[tuple, Lattice] = {}
    for i, a in enumerate(c):
        for b in c[i + 1:]:
            for k in range(1, 5):
                p = (b - a) / k
                if not MIN_CELL <= p <= MAX_CELL:
                    continue
                idx = [round((x - a) / p) for x in c]
                pts = [(j, x) for x, j in zip(c, idx) if abs(x - (a + j * p)) <= tol]
                hit = {j for j, _ in pts}
                if len(hit) < 2:
                    continue
                misses = len(set(range(min(hit), max(hit) + 1)) - hit)
                outliers = len(c) - len(pts)
                score = len(hit) - 0.75 * misses - 0.5 * outliers
                if score <= 0:
                    continue
                js = np.array([j for j, _ in pts], float)
                xs = np.array([x for _, x in pts], float)
                p2, a2 = np.polyfit(js, xs, 1)
                key = tuple(sorted(x for _, x in pts))
                if key not in found or found[key].score < score:
                    found[key] = Lattice(float(a2), float(p2), key, outliers, score)
    ranked = sorted(found.values(), key=lambda L: (-L.score, -L.pitch))[:keep]
    return ranked + [Lattice(x, None, (x,), len(c) - 1, 0.0) for x in c]


def grow(v: View, L: Lattice, axis: str, other: tuple[float, float], limit: float, edge: float) -> tuple[float, ...]:
    """The lattice lines from the first to the last supported one, then outwards one cell at a time while that
    cell holds artwork and stays on the page. A single cut (no pitch) gets a cell either side reaching `edge`
    past the artwork."""
    tol = 2 * MM
    lo_ext, hi_ext = other[2], other[3]
    if L.pitch is None:
        mid = L.offset
        lo, hi = max(0.0, lo_ext - edge), min(limit, hi_ext + edge)
        if abs((mid - lo) - (hi - mid)) > 0.1 * (hi - lo):
            return ()                  # a lone cut splits the artwork into two alike halves, or it's not a cut
        return (lo, mid, hi)
    a, p = L.offset, L.pitch
    js = sorted({round((x - a) / p) for x in L.inliers})
    lines = [a + j * p for j in range(js[0], js[-1] + 1)]

    def has_art(lo: float, hi: float) -> bool:
        r = (pymupdf.Rect(lo, other[0], hi, other[1]) if axis == "x" else pymupdf.Rect(other[0], lo, other[1], hi))
        return v.ink_share(r, inset=1.5 * MM) > 0.003

    while lines[0] - p >= -tol and has_art(lines[0] - p, lines[0]):
        lines.insert(0, max(0.0, lines[0] - p))
    while lines[-1] + p <= limit + tol and has_art(lines[-1], lines[-1] + p):
        lines.append(min(limit, lines[-1] + p))
    return tuple(lines)


# ── is it the same card? ──────────────────────────────────────────────────────
NEAR = 1.5     # pt: the same thing drawn again lands this close to the same place in its cell


@dataclass
class Sig:
    """What one cell shows, for comparing with another: what is drawn there (visible text, which pictures, which
    shapes, each relative to the cell) and, for pages that are only a scan, the blurred picture."""
    text: list
    images: list
    paths: list
    full: np.ndarray

    @property
    def structured(self) -> bool:
        return bool(self.text or self.images or self.paths)


def _page_parts(v: View):
    """Everything drawn on the page that might belong to one card, worked out once per page:
    visible text spans, pictures, and filled or stroked shapes, each as (key, rect)."""
    if hasattr(v, "_parts"):
        return v._parts
    page = v.page
    text, images, paths = [], [], []
    if page is not None:
        for t in page.get_texttrace():
            if t.get("opacity", 1) <= 0 or t.get("type") == 3:
                continue          # invisible (an OCR layer): not part of what prints
            chars = "".join(chr(c[0]) for c in t["chars"]).strip()
            if chars:
                text.append((chars, pymupdf.Rect(t["bbox"])))
        for info in page.get_image_info(xrefs=True):
            images.append((info.get("xref") or info.get("digest") or id(info), pymupdf.Rect(info["bbox"])))
        for d in page.get_drawings():
            key = (d.get("type"), tuple(round(c, 2) for c in d["fill"]) if d.get("fill") else None,
                   tuple(round(c, 2) for c in d["color"]) if d.get("color") else None, len(d["items"]))
            paths.append((key, pymupdf.Rect(d["rect"])))
    v._parts = (text, images, paths)
    return v._parts


def _own(parts, r: pymupdf.Rect, whole: bool) -> list:
    """The parts that belong to the card in r, each with its position relative to r. A part belongs if its middle
    is in r and it isn't much bigger than r (cut lines across the block and page-sized scans belong to no card).
    Shapes must lie inside r altogether: a frame or line shared with the neighbours is not part of either."""
    out = []
    for key, b in parts:
        c = pymupdf.Point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2)
        if not (r.x0 <= c.x < r.x1 and r.y0 <= c.y < r.y1) or b.get_area() > 2 * r.get_area():
            continue
        if whole and not b in r + (-NEAR, -NEAR, NEAR, NEAR):
            continue
        out.append((key, b.x0 - r.x0, b.y0 - r.y0, b.x1 - r.x0, b.y1 - r.y0))
    return sorted(out, key=lambda t: (str(t[0]), round(t[2]), round(t[1])))


def _signature(v: View, r: pymupdf.Rect) -> Sig:
    text, images, paths = _page_parts(v)
    a = v.crop(r, inset=1.5 * MM)
    if a.size < 64:
        a = np.full((8, 8), 255, dtype=np.uint8)
    full = np.asarray(Image.fromarray(a).filter(ImageFilter.BoxBlur(1)), dtype=np.float32)
    return Sig(_own(text, r, False), _own(images, r, False), _own(paths, r, True), full)


def _alike(p: list, q: list) -> bool:
    return len(p) == len(q) and all(a[0] == b[0] and all(abs(x - y) <= NEAR for x, y in zip(a[1:], b[1:]))
                                    for a, b in zip(p, q))


def same_card(s1: Sig, s2: Sig) -> bool:
    """Whether two cells hold the same card. Merging two different cards would lose one, while keeping two copies
    of the same card apart only costs a line in the designs list, so this says yes only when sure.

    When the page says what is drawn (text, pictures, shapes), the two must have the same things in the same places:
    a different name or a changed digit makes a different card, however few pixels it changes, and the same picture
    placed twice is the same card however differently it was resampled. A page that is only a scan has nothing to go
    on but its pixels, so those must match almost exactly once lined up (up to SHIFT pixels either way)."""
    if s1.structured or s2.structured:
        return _alike(s1.text, s2.text) and _alike(s1.images, s2.images) and _alike(s1.paths, s2.paths)
    a, b = s1.full, s2.full
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    if abs(a.shape[0] - b.shape[0]) > 2 * SHIFT or abs(a.shape[1] - b.shape[1]) > 2 * SHIFT or h <= 4 * SHIFT or w <= 4 * SHIFT:
        return False
    a, b = a[:h, :w], b[:h, :w]
    core_ = b[2 * SHIFT:h - 2 * SHIFT, 2 * SHIFT:w - 2 * SHIFT]
    for dy in range(-SHIFT, SHIFT + 1):
        for dx in range(-SHIFT, SHIFT + 1):
            moved = a[2 * SHIFT + dy:h - 2 * SHIFT + dy, 2 * SHIFT + dx:w - 2 * SHIFT + dx]
            if float((np.abs(moved - core_) > 32).mean()) < SAME_CARD:
                return True
    return False


def _filled(v: View, g: SheetGrid) -> tuple[int, ...]:
    return tuple(i for i in range(g.cols * g.rows) if v.ink_share(g.cell(i), inset=2 * MM) > 0.003)


def _covers(v: View, g: SheetGrid) -> bool:
    """Nearly all the artwork is inside the grid: a grid that would leave some of it behind is the wrong one."""
    total = int(v.ink.sum())
    inside = v.crop(pymupdf.Rect(g.xs[0], g.ys[0], g.xs[-1], g.ys[-1]) + (-1 * MM, -1 * MM, 1 * MM, 1 * MM))
    return total == 0 or int((inside < INK).sum()) >= 0.98 * total


def _clean_cuts(v: View, g: SheetGrid) -> bool:
    """Every inner cut runs through white (for grids found from white gaps or pictures, whose cuts were partly
    worked out rather than seen): a cut through artwork means the spacing is wrong. Measured as how much of the
    cut's length meets any ink, so a cut through a single line of text already counts."""
    block = pymupdf.Rect(g.xs[0], g.ys[0], g.xs[-1], g.ys[-1])
    half = 0.5 * MM
    for x in g.xs[1:-1]:
        a = v.crop(pymupdf.Rect(x - half, block.y0, x + half, block.y1))
        if a.size and float((a < INK).any(axis=1).mean()) > 0.005:
            return False
    for y in g.ys[1:-1]:
        a = v.crop(pymupdf.Rect(block.x0, y - half, block.x1, y + half))
        if a.size and float((a < INK).any(axis=0).mean()) > 0.005:
            return False
    return True


def _seen_cut(v: View, pos: float, axis: str, block: pymupdf.Rect) -> bool:
    """A cut that is really marked on the page: a line along (nearly) the whole block, breaks under 10 mm allowed,
    or crop ticks just outside the block at both ends."""
    half = 0.5 * MM
    if axis == "x":
        strip = v.crop(pymupdf.Rect(pos - half, block.y0, pos + half, block.y1))
        ends = (pymupdf.Rect(pos - half, block.y0 - 12 * MM, pos + half, block.y0 - 1 * MM),
                pymupdf.Rect(pos - half, block.y1 + 1 * MM, pos + half, block.y1 + 12 * MM))
        along = (strip < INK).any(axis=1) if strip.size else np.zeros(0, bool)
    else:
        strip = v.crop(pymupdf.Rect(block.x0, pos - half, block.x1, pos + half))
        ends = (pymupdf.Rect(block.x0 - 12 * MM, pos - half, block.x0 - 1 * MM, pos + half),
                pymupdf.Rect(block.x1 + 1 * MM, pos - half, block.x1 + 12 * MM, pos + half))
        along = (strip < INK).any(axis=0) if strip.size else np.zeros(0, bool)
    if along.size:
        on = np.flatnonzero(along)
        if on.size:
            gaps = np.flatnonzero(np.diff(on) > v.px(10 * MM))
            starts = np.concatenate(([on[0]], on[gaps + 1]))
            stops = np.concatenate((on[gaps], [on[-1]]))
            if (stops - starts).max() >= 0.8 * along.size:
                return True
    return all(v.ink_share(r) > 0.02 for r in ends)


def _believable(v: View, g: SheetGrid, outliers: int, inliers: int, single_cut: tuple[bool, bool] = (False, False)) -> bool:
    """Whether a grid really is a sheet of cards, not a label, flyer or invoice that happens to have lines or
    white bands in it. The grid must hold all the artwork, and a grid worked out from gaps must not cut through any.
    Cells that repeat are then the strongest sign. Without repeats it takes a real grid (2 × 2 or more, 4 cells with
    artwork): cut lines with few stray ones, every inner cut drawn right across the block (or ticked at both ends);
    or white gaps between alike blocks, evenly spaced on at least one axis."""
    if g.cols * g.rows < 2 or len(g.filled) < 2:
        return False
    sizes = [b - a for a, b in zip(g.xs, g.xs[1:])] + [b - a for a, b in zip(g.ys, g.ys[1:])]
    if any(not MIN_CELL * 0.9 <= s <= MAX_CELL for s in sizes):
        return False
    if not _covers(v, g) or (g.source == "gutters" and not _clean_cuts(v, g)):
        return False
    sigs = [_signature(v, g.cell(i)) for i in g.filled]
    repeats = sum(any(same_card(s, t) for j, t in enumerate(sigs) if j != i) for i, s in enumerate(sigs))
    if repeats >= max(2, len(sigs) // 2):
        return True
    if g.cols < 2 or g.rows < 2 or len(g.filled) < 4:
        return False
    if g.source == "lines":
        block = pymupdf.Rect(g.xs[0], g.ys[0], g.xs[-1], g.ys[-1])
        return (outliers <= inliers and all(_seen_cut(v, x, "x", block) for x in g.xs[1:-1])
                and all(_seen_cut(v, y, "y", block) for y in g.ys[1:-1]))
    if all(single_cut):
        return False       # one white band each way splits plenty of single documents into four
    shares = [v.ink_share(g.cell(i), inset=2 * MM) for i in g.filled]
    return max(shares) <= 4 * min(shares)      # white gaps between blocks of artwork that are alike


def detect(page: pymupdf.Page, v: View | None = None) -> SheetGrid | None:
    """The grid of cards on a page that holds several, or None for an ordinary page (one card, a flyer, a label)."""
    if max(page.rect.width, page.rect.height) < MIN_PAGE_LONG:
        return None
    v = v or view(page)
    ext = content_extent(v)
    if ext is None:
        return None
    signals = (
        ("lines", lambda ax: raster_lines(v, ext, ax) + vector_lines(page, ext, ax), 1 * MM),
        ("objects", lambda ax: repeated_objects(page, ax), 1 * MM),
        ("gutters", lambda ax: gutters(v, ext, ax), 2.5 * MM),
    )
    for source, cands_of, tol in signals:
        options = {}
        for ax in ("x", "y"):
            c = cands_of(ax)
            widths = v.__dict__.get("_gutter_w", {}).get(ax, {}) if source == "gutters" else {}
            lo, hi = (ext.x0, ext.x1) if ax == "x" else (ext.y0, ext.y1)
            other = (ext.y0, ext.y1, lo, hi) if ax == "x" else (ext.x0, ext.x1, lo, hi)
            limit = page.rect.width if ax == "x" else page.rect.height
            opts = []
            for L in fit_axis(c, tol) if c else []:
                # past the artwork, a card reaches as far as half the gap its cuts sit in (the white it leaves)
                ws = sorted(min(widths.items(), key=lambda kv: abs(kv[0] - x))[1] for x in L.inliers) if widths else []
                edge = ws[len(ws) // 2] / 2 if ws else 0.0
                if len(lines := grow(v, L, ax, other, limit, edge)) >= 2:
                    opts.append((lines, L))
            if source != "lines" or not c:
                opts.append(((lo, hi), None))     # no cuts this way: one row (column) over the artwork
            options[ax] = opts
        found = []
        for xs, Lx in options["x"]:
            for ys, Ly in options["y"]:
                if (len(xs) - 1) * (len(ys) - 1) < 2:
                    continue
                g = SheetGrid(tuple(max(0.0, x) for x in xs), tuple(max(0.0, y) for y in ys), source)
                g = SheetGrid(g.xs, g.ys, source, _filled(v, g))
                ins = sum(len(L.inliers) for L in (Lx, Ly) if L)
                outs = sum(L.outliers for L in (Lx, Ly) if L)
                single = (Lx is not None and Lx.pitch is None, Ly is not None and Ly.pitch is None)
                if _believable(v, g, outs, ins, single):
                    if source != "gutters":
                        return g
                    found.append(g)
        if found:
            # White gaps also open up inside cards (between a name and a logo), and those can line up too. Of the
            # grids that hold up, the one whose cards are nearest a size people print cards in is the real one.
            return min(found, key=lambda g: _off_standard(g.cell_mm))
    return None


STANDARD_MM = sorted({(w, h) for _, w, h in CARD_SIZES.values()} | {(63.0, 88.0), (90.0, 50.0), (90.0, 55.0)})


def _off_standard(cell: tuple[float, float]) -> float:
    """How far (mm) a card size is from the nearest usual one, either way up."""
    w, h = cell
    return min(min(abs(w - a) + abs(h - b), abs(w - b) + abs(h - a)) for a, b in STANDARD_MM)


# ── manual grids ──────────────────────────────────────────────────────────────
def manual_grid(page: pymupdf.Page, cols: int, rows: int, left: float, top: float, right: float, bottom: float,
                v: View | None = None) -> SheetGrid:
    """An even grid between the given edges (mm from the page's top-left), as typed into the review form."""
    w, h = page.rect.width, page.rect.height
    x0, x1 = sorted((min(max(left * MM, 0), w), min(max(right * MM, 0), w)))
    y0, y1 = sorted((min(max(top * MM, 0), h), min(max(bottom * MM, 0), h)))
    cols, rows = max(1, cols), max(1, rows)
    xs = tuple(x0 + (x1 - x0) * i / cols for i in range(cols + 1))
    ys = tuple(y0 + (y1 - y0) * i / rows for i in range(rows + 1))
    g = SheetGrid(xs, ys, "manual")
    v = v or view(page)
    return SheetGrid(xs, ys, "manual", _filled(v, g))


def guess(page: pymupdf.Page) -> SheetGrid:
    """A starting point for a manual split when nothing was detected: 2 × 5 over the artwork (the usual business
    card sheet)."""
    v = view(page)
    ext = content_extent(v) or page.rect
    return manual_grid(page, 2, 5, ext.x0 / MM, ext.y0 / MM, ext.x1 / MM, ext.y1 / MM, v)


# ── backs ─────────────────────────────────────────────────────────────────────
def pair_cell(g: SheetGrid, i: int, layout: str) -> int:
    """Which cell of the source file's back page lies behind front cell i (both seen the right way up).

    long: the file was made to be turned over left to right (the usual double-sided setting), so columns mirror.
    short: turned over top to bottom, so rows mirror. same: the backs sit in the same places as the fronts."""
    r, c = divmod(i, g.cols)
    if layout == "long":
        c = g.cols - 1 - c
    elif layout == "short":
        r = g.rows - 1 - r
    return r * g.cols + c


def back_grid(g: SheetGrid, back: pymupdf.Page, layout: str) -> SheetGrid:
    """The front's grid as it falls on the back page (mirrored the way the paper turns), in reading order."""
    w, h = back.rect.width, back.rect.height
    xs = tuple(sorted(w - x for x in g.xs)) if layout == "long" else g.xs
    ys = tuple(sorted(h - y for y in g.ys)) if layout == "short" else g.ys
    return SheetGrid(xs, ys, g.source)


def blocks(v: View, area: pymupdf.Rect, min_gap: float = 2 * MM) -> list[pymupdf.Rect]:
    """Separate pieces of artwork in `area`, by cutting along white bands again and again (XY-cut)."""
    out: list[pymupdf.Rect] = []
    gap = max(1, v.px(min_gap))

    def cut(r: pymupdf.Rect, depth: int = 0):
        a = v.crop(r)
        if not a.size:
            return
        ink = a < INK
        cols = np.flatnonzero(ink.any(axis=0))
        rows = np.flatnonzero(ink.any(axis=1))
        if not cols.size:
            return
        s = v.scale
        x0, y0 = v.px(max(r.x0, 0)) * s, v.px(max(r.y0, 0)) * s
        tight = pymupdf.Rect(x0 + cols[0] * s, y0 + rows[0] * s, x0 + (cols[-1] + 1) * s, y0 + (rows[-1] + 1) * s)
        if depth > 12:
            out.append(tight)
            return
        for axis_ink, along in ((ink.any(axis=0), "x"), (ink.any(axis=1), "y")):
            idx = np.flatnonzero(axis_ink)
            breaks = np.flatnonzero(np.diff(idx) > gap)
            if breaks.size:
                cuts = [(idx[b] + idx[b + 1] + 1) / 2 * s for b in breaks]
                edges = [(tight.x0 if along == "x" else tight.y0)] + [(x0 if along == "x" else y0) + c for c in cuts] + \
                        [(tight.x1 if along == "x" else tight.y1)]
                for lo, hi in zip(edges, edges[1:]):
                    sub = pymupdf.Rect(lo, tight.y0, hi, tight.y1) if along == "x" else pymupdf.Rect(tight.x0, lo, tight.x1, hi)
                    cut(sub, depth + 1)
                return
        out.append(tight)

    cut(area & v.rect)
    return out


def back_art(v: View, bg: SheetGrid, cell: int) -> pymupdf.Rect | None:
    """The artwork behind one card on the source back page: every piece whose middle falls in that cell, together,
    plus this cell's share of any piece too big to be one card's (full-bleed backs butted together). None if none."""
    r = bg.cell(cell)
    found = pymupdf.Rect()
    for b in _back_blocks(v, bg):
        if b.get_area() > 1.5 * r.get_area():
            found |= (b & r) if b.intersects(r) else pymupdf.Rect()   # artwork running across several cards: each gets its part
            continue
        c = pymupdf.Point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2)
        if r.x0 <= c.x < r.x1 and r.y0 <= c.y < r.y1:
            found |= b
    return None if found.is_empty else found


def _back_blocks(v: View, bg: SheetGrid) -> list[pymupdf.Rect]:
    if not hasattr(v, "_blocks"):
        area = pymupdf.Rect(bg.xs[0], bg.ys[0], bg.xs[-1], bg.ys[-1]) + (-20 * MM, -20 * MM, 20 * MM, 20 * MM)
        # tiny specks (scanner dust, stray dots) are not artwork
        v._blocks = [b for b in blocks(v, area) if b.width * b.height > (1.5 * MM) ** 2]
    return v._blocks


# ── splitting ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Card:
    label: str
    front: int            # page of the split file
    back: int | None
    count: int            # how many times it was on the sheet


def split(src: pymupdf.Document, front_i: int, g: SheetGrid, back_i: int | None = None, layout: str = "long",
          stem: str = "card", back_src: pymupdf.Document | None = None) -> tuple[bytes, list[Card]]:
    """One page per distinct card (fronts cut on the grid; backs found by pair_cell, re-centred on a page the size
    of the card) as PDF bytes that are the same every time for the same input, and the cards in reading order.
    Cards whose front and back both look the same are one card, counted. The back page is page back_i of
    back_src, or of src when the backs are in the same file."""
    if layout not in LAYOUTS:
        raise ValueError("layout")
    fv = view(src[front_i])
    fsrc, front_i = straightened(src, front_i, fv.angle)
    filled = g.filled or tuple(range(g.cols * g.rows))
    bdoc = back_src or src
    bv = view(bdoc[back_i]) if back_i is not None else None
    bsrc, back_i = straightened(bdoc, back_i, bv.angle) if bv is not None else (bdoc, back_i)
    bpage = bsrc[back_i] if back_i is not None else None
    bg = back_grid(g, bpage, layout) if bpage is not None else None

    found: list[tuple[pymupdf.Rect, pymupdf.Rect | None, pymupdf.Rect | None]] = []   # (front cell, back art, back cell)
    for i in filled:
        cell = g.cell(i)
        if bv is not None:
            j = pair_cell(g, i, layout)
            found.append((cell, back_art(bv, bg, j), bg.cell(j)))
        else:
            found.append((cell, None, None))

    groups: list[list[int]] = []
    sigs = [(_signature(fv, f), _signature(bv, b) if b is not None else None) for f, b, _ in found]
    for k, (sf, sb) in enumerate(sigs):
        for grp in groups:
            tf, tb = sigs[grp[0]]
            if same_card(sf, tf) and ((sb is None and tb is None) or (sb is not None and tb is not None and same_card(sb, tb))):
                grp.append(k)
                break
        else:
            groups.append([k])

    out = pymupdf.open()
    cards: list[Card] = []
    for n, grp in enumerate(groups):
        cell, art, bcell = found[grp[0]]
        page = out.new_page(width=cell.width, height=cell.height)
        page.show_pdf_page(page.rect, fsrc, front_i, clip=cell)
        fpage_no = out.page_count - 1
        bpage_no = None
        if bpage is not None and art is not None:
            bp = out.new_page(width=cell.width, height=cell.height)
            if art.get_area() >= FULL_BLEED * bcell.get_area():
                bp.show_pdf_page(bp.rect, bsrc, back_i, clip=bcell)
            else:
                k = min(1.0, cell.width / art.width, cell.height / art.height)
                w, h = art.width * k, art.height * k
                x, y = (cell.width - w) / 2, (cell.height - h) / 2
                bp.show_pdf_page(pymupdf.Rect(x, y, x + w, y + h), bsrc, back_i, clip=art)
            bpage_no = out.page_count - 1
        label = stem if len(groups) == 1 else f"{stem} card {n + 1}"
        cards.append(Card(label, fpage_no, bpage_no, len(grp)))
    out.set_metadata({"keywords": SPLIT_MARK, "creator": "rmlabels", "producer": "rmlabels"})
    data = out.tobytes(garbage=3, deflate=True, no_new_id=True)
    out.close()
    return data, cards


# ── plan settings ─────────────────────────────────────────────────────────────
def suggest_params(g: SheetGrid, current: CardParams) -> tuple[CardParams, str]:
    """Plan settings that print this sheet's cards the way it had them: same size (a standard one if within 1 mm),
    no gap (the cells already include whatever white was between the cards), same rows and columns. If that block
    doesn't fit inside the printer's margins the cards are shrunk a little (to 97% at most) to keep the count;
    beyond that they keep their size and fewer fit. Returns (params, a sentence saying what was done)."""
    cw, ch = g.cell_mm
    floor1 = lambda x: math.floor(x * 10 + 1e-6) / 10
    aw, ah = SHEET_W - 2 * MIN_MARGIN, SHEET_H - 2 * MIN_MARGIN
    s = min(1.0, aw / (g.cols * cw), ah / (g.rows * ch))
    cols, rows, note = g.cols, g.rows, ""
    if s < 1.0 and s >= 0.97:
        cw, ch = cw * s, ch * s
        note = f" shrunk to {s:.1%} to fit inside the printer's margins"
    elif s < 0.97:
        cols = rows = 0
        note = f"; {g.cols} × {g.rows} of them don't fit inside the printer's margins, so the sheet takes as many as fit"
    size = "custom"
    for key, (_, w, h) in CARD_SIZES.items():
        if abs(w - cw) <= 1 and abs(h - ch) <= 1:
            size, cw, ch = key, w, h
            break
    cw, ch = floor1(cw), floor1(ch)
    p = CardParams(size=size, card_w=cw if size == "custom" else current.card_w, card_h=ch if size == "custom" else current.card_h,
                   gutter=0.0, margin=MIN_MARGIN, cols=cols, rows=rows, count=0, flip=current.flip, fit=current.fit,
                   marks=current.marks)
    what = CARD_SIZES[size][0] if size != "custom" else f"{cw:g} × {ch:g} mm"
    grid_ = f", {cols} across × {rows} down" if cols else ""
    return p, f"{what} cards, no gap{grid_}" + (f" ({note.strip()})" if note.startswith(" shrunk") else note)


# ── preview ───────────────────────────────────────────────────────────────────
def overlay_png(page: pymupdf.Page, g: SheetGrid, dpi: int = 72, numbers: bool = True,
                order: list[int] | None = None) -> bytes:
    """The page with the grid drawn over it in red, each cell numbered (filled cells only), for the review."""
    long_in = max(page.rect.width, page.rect.height) / 72
    dpi = max(20, min(dpi, int(1200 / long_in)))
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=15)
    k = pix.width / page.rect.width
    red = (220, 30, 30)
    for x in g.xs:
        d.line([(x * k, g.ys[0] * k), (x * k, g.ys[-1] * k)], fill=red, width=2)
    for y in g.ys:
        d.line([(g.xs[0] * k, y * k), (g.xs[-1] * k, y * k)], fill=red, width=2)
    filled = set(g.filled or range(g.cols * g.rows))
    if numbers:
        for i in range(g.cols * g.rows):
            r = g.cell(i)
            label = str((order[i] if order else i) + 1) if i in filled else "–"
            cx, cy = (r.x0 + r.x1) / 2 * k, (r.y0 + r.y1) / 2 * k
            d.ellipse([cx - 13, cy - 13, cx + 13, cy + 13], fill=(255, 255, 255), outline=red, width=2)
            d.text((cx, cy), label, fill=red, anchor="mm", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
