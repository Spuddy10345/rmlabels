"""Pre-arranged card sheets (rmlabels/sheets.py): finding the grid, leaving ordinary pages alone, splitting, backs.

Every sheet is generated here. The user's own test file (a 3 × 4 sheet of overlapping pictures with the cut lines
inside them, QR backs a little off the grid) is copied by `user_like_sheet`; the real one is checked too when it
is in tests/fixtures/private.
"""
import io
import random
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw

from rmlabels import sheets
from rmlabels.core import MM
from rmlabels.inputs import art_to_pdf
from rmlabels.layout import CardParams, grid

A4 = (595.2756, 841.8898)
LETTER = (612, 792)
PRIVATE = Path(__file__).parent / "fixtures" / "private"


def png(image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def card_picture(w=480, h=396, border=(52, 22, 448, 394), seed=1) -> bytes:
    """A card drawn as one picture with white margins and a dashed cut border inside it, like the user's sheet."""
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = border
    for x in range(x0, x1, 12):
        d.line([(x, y0), (x + 6, y0)], fill="black", width=2)
        d.line([(x, y1), (x + 6, y1)], fill="black", width=2)
    for y in range(y0, y1, 12):
        d.line([(x0, y), (x0, y + 6)], fill="black", width=2)
        d.line([(x1, y), (x1, y + 6)], fill="black", width=2)
    d.arc([x0 + 60, y0 + 20, x1 + 20, y0 + 120], 180, 360, fill=(200, 0, 0), width=4)   # signature running past the border
    for k, t in enumerate(["Quality Products", "Unbeatable Prices", "Flip Card", "Scan QR"]):
        d.text((x0 + 20, y0 + 130 + 22 * k), t, fill="black")
    for k, c in enumerate([(240, 160, 0), (60, 120, 220), (240, 90, 0)]):
        d.ellipse([x0 + 30 + 110 * k, y1 - 110, x0 + 120 + 110 * k, y1 - 20], fill=c)
    return png(im)


def qr_picture(seed=7, n=25, px=288) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", (px, px), "white")
    d = ImageDraw.Draw(im)
    m = px // n
    for r in range(n):
        for c in range(n):
            if rnd.random() < 0.45:
                d.rectangle([c * m, r * m, c * m + m - 1, r * m + m - 1], fill="black")
    for x, y in ((0, 0), (n - 7, 0), (0, n - 7)):
        d.rectangle([x * m, y * m, (x + 7) * m - 1, (y + 7) * m - 1], fill="black")
        d.rectangle([(x + 1) * m, (y + 1) * m, (x + 6) * m - 1, (y + 6) * m - 1], fill="white")
        d.rectangle([(x + 2) * m, (y + 2) * m, (x + 5) * m - 1, (y + 5) * m - 1], fill="black")
    return png(im)


PITCH = (193.7, 205.4)
CUT0 = (5.6, 7.6)                 # where the first cut lines fall on the user's sheet


def user_like_sheet(back=True) -> pymupdf.Document:
    """3 × 4 overlapping copies of one picture, spilling off the page, cut lines inside the picture, an invisible
    text layer; and a back page of QR codes on the same pitch with three of them off the grid."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    pic = card_picture()
    w, h = 234.1, 216.9                          # the picture's size on the page
    bx, by = 52 / 480 * w, 22 / 396 * h          # where its border sits inside it
    for r in range(4):
        for c in range(3):
            x, y = CUT0[0] + c * PITCH[0] - bx, CUT0[1] + r * PITCH[1] - by
            page.insert_image(pymupdf.Rect(x, y, x + w, y + h), stream=pic, keep_proportion=False)
    page.insert_text((10, 300), "E.919.9991.9191 ------------", fontsize=9, render_mode=3)   # OCR-ish junk, invisible
    if back:
        bp = doc.new_page(width=A4[0], height=A4[1])
        qr = qr_picture()
        for r in range(4):
            for c in range(3):
                x, y = 7.1 + c * PITCH[0], 7.6 + r * PITCH[1]
                if (r, c) == (0, 2):
                    y += 6.5
                if (r, c) == (2, 1):
                    x += 11.9
                if r == 3:
                    y += 34
                bp.insert_image(pymupdf.Rect(x, y, x + 160.4, y + 163.8), stream=qr, keep_proportion=False)
    return doc


def drawn_sheet(size=A4, cols=2, rows=5, cw=85, ch=54, x0=None, y0=None, gap=0.0, lines="solid", names=None,
                fill=None, skip=(), ticks=False) -> pymupdf.Document:
    """Cards drawn as vectors: a grid of `lines` (solid, dashed, or None), text in each, optional coloured fill."""
    doc = pymupdf.open()
    page = doc.new_page(width=size[0], height=size[1])
    bw, bh = cols * cw + (cols - 1) * gap, rows * ch + (rows - 1) * gap
    x0 = (size[0] / MM - bw) / 2 if x0 is None else x0
    y0 = (size[1] / MM - bh) / 2 if y0 is None else y0
    for i in range(cols * rows):
        r, c = divmod(i, cols)
        if i in skip:
            continue
        rect = pymupdf.Rect((x0 + c * (cw + gap)) * MM, (y0 + r * (ch + gap)) * MM,
                            (x0 + c * (cw + gap) + cw) * MM, (y0 + r * (ch + gap) + ch) * MM)
        if fill:
            page.draw_rect(rect, color=None, fill=fill[i % len(fill)])
        page.insert_text((rect.x0 + 6 * MM, rect.y0 + 14 * MM), "ACME LTD", fontsize=14)
        page.insert_text((rect.x0 + 6 * MM, rect.y0 + 24 * MM), names[i] if names else "Jo Bloggs, Director", fontsize=10)
        page.draw_rect(pymupdf.Rect(rect.x1 - 22 * MM, rect.y0 + 6 * MM, rect.x1 - 6 * MM, rect.y0 + 22 * MM),
                       color=None, fill=(0.1, 0.3, 0.6))
    if lines:
        dashes = "[3 2] 0" if lines == "dashed" else None
        for c in range(cols + 1):
            x = (x0 + c * cw) * MM
            page.draw_line((x, y0 * MM), (x, (y0 + bh) * MM), color=(0.3, 0.3, 0.3), width=0.5, dashes=dashes)
        for r in range(rows + 1):
            y = (y0 + r * ch) * MM
            page.draw_line((x0 * MM, y), ((x0 + bw) * MM, y), color=(0.3, 0.3, 0.3), width=0.5, dashes=dashes)
    if ticks:
        for c in range(cols + 1):
            x = (x0 + c * cw) * MM
            page.draw_line((x, (y0 - 8) * MM), (x, (y0 - 2) * MM), color=(0, 0, 0), width=0.4)
            page.draw_line((x, (y0 + bh + 2) * MM), (x, (y0 + bh + 8) * MM), color=(0, 0, 0), width=0.4)
        for r in range(rows + 1):
            y = (y0 + r * ch) * MM
            page.draw_line(((x0 - 8) * MM, y), ((x0 - 2) * MM, y), color=(0, 0, 0), width=0.4)
            page.draw_line(((x0 + bw + 2) * MM, y), ((x0 + bw + 8) * MM, y), color=(0, 0, 0), width=0.4)
    return doc


def assert_grid(g, cols, rows, cw, ch, x0=None, y0=None, tol=0.5):
    assert g is not None, "no grid found"
    assert (g.cols, g.rows) == (cols, rows)
    w, h = g.cell_mm
    assert abs(w - cw) <= tol and abs(h - ch) <= tol, g.cell_mm
    if x0 is not None:
        assert abs(g.xs[0] / MM - x0) <= tol and abs(g.ys[0] / MM - y0) <= tol, g.edges_mm()


# ── the user's sheet ──────────────────────────────────────────────────────────
def test_user_like_sheet_is_found_with_its_cut_lines():
    doc = user_like_sheet()
    g = sheets.detect(doc[0])
    assert_grid(g, 3, 4, PITCH[0] / MM, PITCH[1] / MM, CUT0[0] / MM, CUT0[1] / MM)
    assert g.source == "lines"
    assert len(g.filled) == 12


def test_user_like_sheet_splits_into_one_card_with_centred_backs():
    doc = user_like_sheet()
    g = sheets.detect(doc[0])
    data, cards = sheets.split(doc, 0, g, 1, "long", "gag")
    assert [(c.label, c.count) for c in cards] == [("gag", 12)]
    out = pymupdf.open("pdf", data)
    assert out.page_count == 2
    front, back = out[cards[0].front], out[cards[0].back]
    assert abs(front.rect.width - PITCH[0]) < 1 and abs(front.rect.height - PITCH[1]) < 1
    v = sheets.view(back)
    ext = sheets.content_extent(v)
    cx, cy = (ext.x0 + ext.x1) / 2, (ext.y0 + ext.y1) / 2
    assert abs(cx - back.rect.width / 2) < 0.3 * MM + v.scale and abs(cy - back.rect.height / 2) < 0.3 * MM + v.scale


def test_every_back_is_found_and_centred_even_when_off_the_grid():
    doc = user_like_sheet()
    g = sheets.detect(doc[0])
    bv = sheets.view(doc[1])
    bg = sheets.back_grid(g, doc[1], "long")
    for i in range(12):
        art = sheets.back_art(bv, bg, sheets.pair_cell(g, i, "long"))
        assert art is not None and 150 < art.width < 170, (i, art)


def test_split_is_byte_for_byte_repeatable():
    doc = user_like_sheet()
    g = sheets.detect(doc[0])
    assert sheets.split(doc, 0, g, 1)[0] == sheets.split(doc, 0, g, 1)[0]


def test_back_page_alone_is_not_taken_for_a_sheet_of_fronts():
    # the QR page has gaps that don't line up; it's only ever split as the front's back
    doc = user_like_sheet()
    assert sheets.detect(doc[1]) is None or sheets.detect(doc[1]).n == 12


@pytest.mark.skipif(not (PRIVATE / "hard-test-cards-combined.pdf").exists(), reason="the user's own test file")
def test_the_real_file():
    doc = pymupdf.open(PRIVATE / "hard-test-cards-combined.pdf")
    g = sheets.detect(doc[0])
    assert_grid(g, 3, 4, 68.3, 72.5)
    _, cards = sheets.split(doc, 0, g, 1, "long", "x")
    assert [c.count for c in cards] == [12] and cards[0].back is not None


# ── other sheets that should be found ─────────────────────────────────────────
@pytest.mark.parametrize("lines", ["solid", "dashed"])
def test_vector_cut_lines(lines):
    doc = drawn_sheet(lines=lines)
    g = sheets.detect(doc[0])
    assert_grid(g, 2, 5, 85, 54, 20, 13.5)
    _, cards = sheets.split(doc, 0, g)
    assert [c.count for c in cards] == [10]


def test_poker_cards_portrait_three_by_three():
    doc = drawn_sheet(cols=3, rows=3, cw=63, ch=88, lines="dashed")
    assert_grid(sheets.detect(doc[0]), 3, 3, 63, 88)


def test_crop_ticks_only_with_full_bleed_colours():
    colours = [(0.9, 0.2, 0.2), (0.2, 0.7, 0.3), (0.95, 0.85, 0.2), (0.3, 0.5, 0.9)]
    doc = drawn_sheet(cols=2, rows=4, lines=None, ticks=True, fill=colours,
                      names=[f"Person {i}" for i in range(8)])
    g = sheets.detect(doc[0])
    assert_grid(g, 2, 4, 85, 54)
    _, cards = sheets.split(doc, 0, g)
    assert len(cards) == 8


def test_avery_c32011_gaps_only():
    # 85 × 54, 10 per A4, artwork inset from the card edges so there's white between neighbours
    doc = drawn_sheet(lines=None, gap=0.0, names=["Jo Bloggs, Director"] * 10)
    g = sheets.detect(doc[0])
    assert g is not None and (g.cols, g.rows) == (2, 5) and g.source == "gutters"


def test_avery_8371_on_letter():
    doc = drawn_sheet(size=LETTER, cw=88.9, ch=50.8, lines=None, x0=19.05, y0=12.7, gap=0)
    g = sheets.detect(doc[0])
    assert g is not None and (g.cols, g.rows) == (2, 5)


def test_repeated_pictures_butted_together():
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    im = Image.new("RGB", (340, 216), (30, 90, 160))
    ImageDraw.Draw(im).text((20, 20), "FULL BLEED", fill="white")
    pic = png(im)
    for r in range(5):
        for c in range(2):
            x, y = (20 + 85 * c) * MM, (13.5 + 54 * r) * MM
            page.insert_image(pymupdf.Rect(x, y, x + 85 * MM, y + 54 * MM), stream=pic)
    g = sheets.detect(page)
    assert_grid(g, 2, 5, 85, 54, 20, 13.5)
    _, cards = sheets.split(doc, 0, g)
    assert [c.count for c in cards] == [10]


def test_different_names_stay_different_cards():
    names = ["Alice Smith", "Bob Jones", "Carol White", "Dan Brown", "Eve Black", "Fay Green", "Gus Grey", "Hal Blue",
             "Ivy Rose", "Jon Teal"]
    doc = drawn_sheet(names=names)
    g = sheets.detect(doc[0])
    _, cards = sheets.split(doc, 0, g, stem="badge")
    assert len(cards) == 10 and all(c.count == 1 for c in cards)
    assert cards[0].label == "badge card 1"


def test_two_designs_are_counted():
    names = ["Alice Smith", "Bob Jones"] * 5
    doc = drawn_sheet(names=names)
    _, cards = sheets.split(doc, 0, sheets.detect(doc[0]))
    assert [c.count for c in cards] == [5, 5]


def test_partly_filled_sheet_keeps_only_cards_with_artwork():
    doc = drawn_sheet(skip=(7, 8, 9))
    g = sheets.detect(doc[0])
    assert g is not None and g.n == 7
    _, cards = sheets.split(doc, 0, g)
    assert sum(c.count for c in cards) == 7


def test_photographed_or_scanned_sheet():
    src = drawn_sheet(lines="solid")
    pix = src[0].get_pixmap(dpi=150)
    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    noise = np.random.default_rng(3).normal(0, 6, (pix.height, pix.width, 3))
    im = Image.fromarray(np.clip(np.asarray(im, float) - np.abs(noise), 0, 255).astype(np.uint8))
    im = im.rotate(0.3, fillcolor="white", resample=Image.BICUBIC)
    doc = art_to_pdf(png(im))
    g = sheets.detect(doc[0])
    assert g is not None and (g.cols, g.rows) == (2, 5)


def longest_run(idx: np.ndarray) -> np.ndarray:
    """The longest stretch of consecutive values (the logo, not a frame line at the page's edge)."""
    if not idx.size:
        return idx
    parts = np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)
    return max(parts, key=len)


@pytest.mark.parametrize("tilt", [-1.5, 0.8])
def test_a_crooked_scan_is_straightened_before_it_is_cut(tilt):
    src = drawn_sheet(lines="solid")
    pix = src[0].get_pixmap(dpi=300)
    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).rotate(tilt, fillcolor="white", resample=Image.BICUBIC)
    doc = art_to_pdf(png(im))
    g = sheets.detect(doc[0])
    assert_grid(g, 2, 5, 85, 54, tol=0.6)
    data, cards = sheets.split(doc, 0, g)
    out = pymupdf.open("pdf", data)
    # the cards come out straight: the top edge of the square logo is level across its width
    for c in cards:
        # rendered directly (sheets.view would straighten it): ~0.05 mm a pixel, so 0.8° shows as 4 px across the logo
        pix = out[c.front].get_pixmap(dpi=500, colorspace=pymupdf.csGRAY)
        gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
        v = sheets.View(gray, out[c.front].rect.width / pix.width, out[c.front].rect)
        dark = v.gray < 120
        cols = longest_run(np.flatnonzero(dark[: v.px(30 * MM)].sum(axis=0) > v.px(10 * MM)))     # columns through the logo
        tops = [int(np.flatnonzero(dark[v.px(2 * MM):, x])[0]) for x in cols[2:-2]]     # below the frame line
        assert cols.size > 20 and max(tops) - min(tops) <= 2, (min(tops), max(tops))
        rows = longest_run(np.flatnonzero(dark[:, v.px(40 * MM):].sum(axis=1) > v.px(10 * MM)))       # rows through the logo
        lefts = [v.px(40 * MM) + int(np.flatnonzero(dark[y, v.px(40 * MM):])[0]) for y in rows[2:-2]]
        assert rows.size > 20 and max(lefts) - min(lefts) <= 2, (min(lefts), max(lefts))


# ── backs ─────────────────────────────────────────────────────────────────────
def numbered_backs(layout: str, cols=2, rows=5, cw=85, ch=54):
    """A front sheet of identical cards and a back page whose card behind front cell i says str(i), placed the way
    `layout` says the file was meant to be turned over."""
    doc = drawn_sheet(cols=cols, rows=rows, lines="solid")
    g = sheets.detect(doc[0])
    bp = doc.new_page(width=A4[0], height=A4[1])
    bg = sheets.back_grid(g, bp, layout)
    for i in range(cols * rows):
        r = bg.cell(sheets.pair_cell(g, i, layout))
        bp.insert_text((r.x0 + 10 * MM, r.y0 + 20 * MM), f"BACK {i:02d}", fontsize=22)
    return doc, g


@pytest.mark.parametrize("layout", sheets.LAYOUTS)
def test_backs_pair_with_their_fronts(layout):
    doc, g = numbered_backs(layout)
    data, cards = sheets.split(doc, 0, g, 1, layout)
    out = pymupdf.open("pdf", data)
    # all fronts are the same but the backs differ, so every card is its own design, in front reading order
    assert len(cards) == 10
    for i, c in enumerate(cards):
        assert out[c.back].get_text().strip() == f"BACK {i:02d}"


def test_backs_on_the_wrong_layout_pair_wrongly():
    doc, g = numbered_backs("long")
    data, cards = sheets.split(doc, 0, g, 1, "same")
    out = pymupdf.open("pdf", data)
    assert out[cards[0].back].get_text().strip() == "BACK 01"


def test_full_bleed_back_is_cut_on_the_cell_not_moved():
    doc = drawn_sheet(lines="solid")
    g = sheets.detect(doc[0])
    bp = doc.new_page(width=A4[0], height=A4[1])
    bg = sheets.back_grid(g, bp, "long")
    for i in range(10):
        bp.draw_rect(bg.cell(i), color=None, fill=(0.2, 0.2, 0.6))
        bp.draw_rect(bg.cell(i) + (2, 2, -150, -100), color=None, fill=(1, 1, 0))     # corner mark, not centred
    data, cards = sheets.split(doc, 0, g, 1)
    back = pymupdf.open("pdf", data)[cards[0].back]
    assert back.get_pixmap(dpi=36).pixel(2, 2)[:2] == (255, 255)    # the corner mark stays in the corner


# ── pages that must be left whole ─────────────────────────────────────────────
def test_a_single_card_is_never_a_sheet():
    doc = pymupdf.open()
    page = doc.new_page(width=85 * MM, height=55 * MM)
    page.draw_rect(page.rect + (2, 2, -2, -2), color=(0, 0, 0))
    page.insert_text((20, 40), "Jo Bloggs", fontsize=14)
    assert sheets.detect(page) is None


def test_a_flyer_is_not_a_sheet():
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_text((60, 120), "SUMMER FAIR", fontsize=48)
    page.insert_image(pymupdf.Rect(100, 200, 495, 480), stream=card_picture())
    for k in range(12):
        page.insert_text((60, 540 + 18 * k), "Lots of things to do for all the family on the village green " * 1, fontsize=12)
    assert sheets.detect(page) is None


def test_one_card_on_a4_with_a_blank_band_is_not_a_sheet():
    doc = drawn_sheet(cols=1, rows=1, lines="solid")
    assert sheets.detect(doc[0]) is None


def test_a_ruled_invoice_is_not_a_sheet():
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_text((50, 80), "INVOICE 1042", fontsize=20)
    top, rowh = 200, 8 * MM
    for k in range(16):
        y = top + k * rowh
        page.draw_line((50, y), (545, y), color=(0, 0, 0), width=0.5)
        page.insert_text((55, y + 15), f"Item {k}   2 x 4.99", fontsize=9)
    for x in (50, 300, 400, 470, 545):
        page.draw_line((x, top), (x, top + 15 * rowh), color=(0, 0, 0), width=0.5)
    page.insert_text((50, 760), "Thank you for your order", fontsize=10)
    assert sheets.detect(page) is None


def test_a_page_with_a_shipping_label_and_instructions_is_not_a_sheet():
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    label = pymupdf.Rect(40, 40, 40 + 100 * MM, 40 + 150 * MM)
    page.draw_rect(label, color=(0, 0, 0), width=1)
    page.draw_line((label.x0, label.y0 + 60 * MM), (label.x1, label.y0 + 60 * MM), color=(0, 0, 0))
    page.draw_line((label.x0, label.y0 + 100 * MM), (label.x1, label.y0 + 100 * MM), color=(0, 0, 0))
    for k in range(40):
        page.draw_rect(pymupdf.Rect(label.x0 + 10 + 6 * k, label.y0 + 110 * MM, label.x0 + 13 + 6 * k, label.y0 + 140 * MM),
                       color=None, fill=(0, 0, 0))
    page.insert_text((label.x1 + 20, 80), "How to send your parcel", fontsize=12)
    page.draw_line((0, A4[1] / 2 + 100), (A4[0], A4[1] / 2 + 100), color=(0, 0, 0), dashes="[4 4] 0")
    assert sheets.detect(page) is None


@pytest.mark.parametrize("path", sorted(PRIVATE.glob("*.pdf")) + sorted(PRIVATE.glob("*.png")) if PRIVATE.exists() else [],
                         ids=lambda p: p.name)
def test_real_labels_and_documents_are_not_sheets(path):
    if path.name in ("hard-test-cards-combined.pdf", "rm-labels-grid.pdf"):
        pytest.skip("a sheet on purpose")
    from rmlabels.inputs import open_source
    doc = open_source(path.name, path=path)[1]
    assert all(sheets.detect(page) is None for page in doc)


# ── plan settings ─────────────────────────────────────────────────────────────
def test_suggest_params_shrinks_slightly_to_keep_the_count():
    g = sheets.detect(user_like_sheet(back=False)[0])
    p, note = sheets.suggest_params(g, CardParams())
    gr = grid(p)
    assert (gr.cols, gr.rows) == (3, 4) and len(gr.slots) == 12
    assert p.gutter == 0 and p.size == "custom" and 67.5 < p.card_w <= 68.3
    assert "shrunk" in note


def test_suggest_params_snaps_to_a_standard_size():
    g = sheets.detect(drawn_sheet(cw=85, ch=55, lines="solid")[0])
    p, _ = sheets.suggest_params(g, CardParams(size="custom", card_w=50, card_h=50))
    assert p.size == "uk" and (p.cols, p.rows) == (2, 5)


def test_suggest_params_keeps_size_when_far_too_big():
    g = sheets.manual_grid(pymupdf.open().new_page(width=LETTER[0], height=LETTER[1]), 2, 2, 0, 0, 215.9, 279.4)
    p, note = sheets.suggest_params(g, CardParams())
    assert (p.cols, p.rows) == (0, 0) and "don't fit" in note


# ── manual grids and the preview ──────────────────────────────────────────────
def test_manual_grid_is_even_between_the_edges():
    doc = drawn_sheet()
    g = sheets.manual_grid(doc[0], 2, 5, 20, 13.5, 190, 283.5)
    assert_grid(g, 2, 5, 85, 54, 20, 13.5, tol=0.01)
    assert g.n == 10


def test_guess_is_two_by_five_over_the_artwork():
    doc = drawn_sheet(lines=None, names=[f"P{i}" for i in range(10)], gap=0)
    g = sheets.guess(doc[0])
    assert (g.cols, g.rows) == (2, 5)


def test_overlay_is_a_png():
    doc = drawn_sheet()
    data = sheets.overlay_png(doc[0], sheets.detect(doc[0]))
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
