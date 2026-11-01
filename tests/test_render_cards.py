import io
import shutil
import subprocess

import pymupdf
import pytest
from PIL import Image

from rmlabels import core, layout, render
from rmlabels.core import MM
from rmlabels.layout import CardParams

RED, BLUE, GREEN, YELLOW, WHITE = (255, 0, 0), (0, 0, 255), (0, 160, 0), (255, 255, 0), (255, 255, 255)


def art_pdf(path, colour, w=85, h=55, marker=True, back=None):
    """A card-shaped PDF: solid colour, plus a black square in the top-left corner so rotation shows. A second page
    (the back) if `back` is a colour."""
    doc = pymupdf.open()
    for c in [colour] + ([back] if back else []):
        page = doc.new_page(width=w * MM, height=h * MM)
        page.draw_rect(page.rect, color=None, fill=tuple(v / 255 for v in c))
        if marker:
            page.draw_rect(pymupdf.Rect(0, 0, 10 * MM, 10 * MM), color=None, fill=(0, 0, 0))
    doc.save(path)
    return str(path)


def design(front, back=None, name="d", front_index=0, back_index=None):
    return {"front_path": front, "front_index": front_index, "front_name": name,
            "back_path": back, "back_index": back_index, "back_name": name if back else None}


def colour_at(page, x_mm, y_mm):
    return page.get_pixmap(dpi=72).pixel(round(x_mm * MM), round(y_mm * MM))


def p(**kw):
    return CardParams.from_form({**CardParams().to_dict(), **kw})


def centre(slot):
    return slot.x + slot.w / 2, slot.y + slot.h / 2


def test_front_has_each_designs_art_in_its_slots_and_nothing_between(tmp_path):
    a, b = art_pdf(tmp_path / "a.pdf", RED, marker=False), art_pdf(tmp_path / "b.pdf", BLUE, marker=False)
    params = p(marks=False)
    g = layout.grid(params)
    sheet, warn = render.cards_sheet(params, g, [design(a), design(b)], layout.assign([5, 5], 10), "front")
    page = sheet[0]
    assert warn == [] and len(sheet) == 1
    for s in g.slots:
        assert colour_at(page, *centre(s)) == (RED if s.index < 5 else BLUE)
    assert colour_at(page, 3, 3) == WHITE                                  # spare paper stays blank
    # the 2 mm gap between the two columns: artwork runs 1 mm into it from each side, leaving no white at the cut
    cut_x = g.cuts_x[1]
    assert colour_at(page, cut_x - 0.7, centre(g.slots[0])[1]) == RED and colour_at(page, cut_x + 0.7, centre(g.slots[1])[1]) == RED


@pytest.mark.parametrize("flip", ["long", "short"])
def test_back_card_is_behind_its_front_card_and_shows_that_designs_back(tmp_path, flip):
    a = art_pdf(tmp_path / "a.pdf", RED, back=GREEN, marker=False)
    b = art_pdf(tmp_path / "b.pdf", BLUE, back=YELLOW, marker=False)
    params = p(marks=False, flip=flip)
    g = layout.grid(params)
    ds = [design(a, a, back_index=1), design(b, b, back_index=1)]
    assigned = layout.assign([5, 5], 10)
    front, _ = render.cards_sheet(params, g, ds, assigned, "front")
    back, _ = render.cards_sheet(params, g, ds, assigned, "back")
    for s in g.slots:
        fx, fy = centre(s)
        # turn the paper over: where is the point behind (fx, fy) on the back page?
        bx, by = (layout.SHEET_W - fx, fy) if flip == "long" else (fx, layout.SHEET_H - fy)
        assert colour_at(front[0], fx, fy) == (RED if assigned[s.index] == 0 else BLUE)
        assert colour_at(back[0], bx, by) == (GREEN if assigned[s.index] == 0 else YELLOW)


def test_short_edge_flip_turns_the_back_artwork_upside_down(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, back=GREEN, marker=True)         # black square top-left on both sides
    params = p(marks=False, flip="short", count=1, cols=1, rows=1, gutter=0)
    g = layout.grid(params)
    ds = [design(a, a, back_index=1)]
    front, _ = render.cards_sheet(params, g, ds, [0], "front")
    back, _ = render.cards_sheet(params, g, ds, [0], "back")
    s = g.slots[0]
    assert colour_at(front[0], s.x + 3, s.y + 3) == (0, 0, 0)             # marker top-left on the front
    x, y, rot = layout.back_position(s, "short")
    assert rot == 180
    assert colour_at(back[0], x + s.w - 3, y + s.h - 3) == (0, 0, 0)      # marker bottom-right on the back page
    assert colour_at(back[0], x + 3, y + 3) == GREEN


def test_long_edge_flip_leaves_the_back_artwork_upright(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, back=GREEN, marker=True)
    params = p(marks=False, flip="long", count=1, cols=1, rows=1, gutter=0)
    g = layout.grid(params)
    back, _ = render.cards_sheet(params, g, [design(a, a, back_index=1)], [0], "back")
    x, y, rot = layout.back_position(g.slots[0], "long")
    assert rot == 0 and colour_at(back[0], x + 3, y + 3) == (0, 0, 0)


def test_shared_back_fills_designs_without_their_own_and_own_back_wins(tmp_path):
    a, b = art_pdf(tmp_path / "a.pdf", RED, marker=False), art_pdf(tmp_path / "b.pdf", BLUE, back=YELLOW, marker=False)
    logo = art_pdf(tmp_path / "logo.pdf", GREEN, marker=False)
    params = p(marks=False)
    g = layout.grid(params)
    ds = [design(a), design(b, b, back_index=1)]
    back, warn = render.cards_sheet(params, g, ds, layout.assign([5, 5], 10), "back", shared_back={"path": logo, "index": 0, "name": "logo"})
    for s in g.slots:
        x, y, _ = layout.back_position(s, "long")
        assert colour_at(back[0], x + s.w / 2, y + s.h / 2) == (GREEN if s.index < 5 else YELLOW)
    blank, _ = render.cards_sheet(params, g, ds, layout.assign([5, 5], 10), "back")   # no shared back: first design's cards stay blank
    x, y, _ = layout.back_position(g.slots[0], "long")
    assert colour_at(blank[0], x + 40, y + 27) == WHITE


def test_nudge_shifts_the_back_page(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, marker=False)
    params = p(marks=False, count=1, cols=1, rows=1, gutter=0)
    g = layout.grid(params)
    s = g.slots[0]
    base, _ = render.cards_sheet(params, g, [design(a, a)], [0], "back")
    moved, _ = render.cards_sheet(params, g, [design(a, a)], [0], "back", nudge=(5.0, 0.0))
    x, y, _ = layout.back_position(s, "long")
    edge = x + s.w + 2                                                   # just past the card's right edge (art bleed is 0 here)
    assert colour_at(base[0], edge, y + 20) == WHITE and colour_at(moved[0], edge, y + 20) == RED


def test_cover_fit_fills_the_card_without_stretching(tmp_path):
    clip = render.cover_clip(pymupdf.Rect(0, 0, 400, 100), 85, 55)        # a very wide picture
    assert clip.width / clip.height == pytest.approx(85 / 55) and (clip.x0 + clip.x1) / 2 == pytest.approx(200)
    clip = render.cover_clip(pymupdf.Rect(0, 0, 100, 400), 85, 55)        # a very tall one
    assert clip.width / clip.height == pytest.approx(85 / 55) and (clip.y0 + clip.y1) / 2 == pytest.approx(200)


def test_contain_keeps_the_whole_picture_with_white_borders(tmp_path):
    a = art_pdf(tmp_path / "wide.pdf", RED, w=170, h=55, marker=False)    # 2:1 into a 85:55 card
    params = p(marks=False, fit="contain", count=1, cols=1, rows=1, gutter=0)
    g = layout.grid(params)
    sheet, _ = render.cards_sheet(params, g, [design(a)], [0], "front")
    s = g.slots[0]
    assert colour_at(sheet[0], s.x + s.w / 2, s.y + s.h / 2) == RED and colour_at(sheet[0], s.x + s.w / 2, s.y + 2) == WHITE


def test_a_missing_or_broken_art_file_is_a_warning_not_a_crash(tmp_path):
    good = art_pdf(tmp_path / "ok.pdf", RED, marker=False)
    broken = tmp_path / "bad.pdf"
    broken.write_bytes(b"%PDF-1.4 not really")
    params = p(marks=False)
    g = layout.grid(params)
    sheet, warn = render.cards_sheet(params, g, [design(good), design(str(broken), name="bad.pdf"), design(str(tmp_path / "gone.pdf"), name="gone.pdf")],
                                     layout.assign([4, 3, 3], 10), "front")
    assert len(warn) == 2 and any("bad.pdf" in w for w in warn) and any("gone.pdf" in w for w in warn)
    assert colour_at(sheet[0], *centre(g.slots[0])) == RED and colour_at(sheet[0], *centre(g.slots[5])) == WHITE


def test_picture_files_keep_their_shape_and_white(tmp_path):
    img = Image.new("RGB", (1050, 600), "white")
    img.paste((255, 0, 0), (0, 0, 200, 600))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    path = tmp_path / "card.png"
    path.write_bytes(buf.getvalue())
    doc = render.open_art(path)
    assert doc.page_count == 1 and doc[0].rect.width / doc[0].rect.height == pytest.approx(1050 / 600)
    assert render.designs_in("card.png", doc) == [("card", 0, None)]


def test_designs_in_pairs_a_two_page_pdf_and_splits_longer_ones(tmp_path):
    two = pymupdf.open(art_pdf(tmp_path / "two.pdf", RED, back=GREEN))
    assert render.designs_in("two.pdf", two) == [("two", 0, 1)]
    four = pymupdf.open()
    for _ in range(4):
        four.new_page()
    assert render.designs_in("four.pdf", four) == [(f"four p{i}", i - 1, None) for i in range(1, 5)]


def ink_near(page, x_mm, y_mm, r=0.8):
    """Is anything darker than near-white within r mm of the point? (Hairlines fall between pixels at low resolution.)"""
    pix = page.get_pixmap(dpi=300, clip=R(x_mm - r, y_mm - r, 2 * r, 2 * r), colorspace=pymupdf.csGRAY)
    return min(pix.samples) < 200


def R(x, y, w, h):
    return render.R(x, y, w, h)


def test_marks_sit_in_the_spare_paper_and_only_on_the_front(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, marker=False)
    params = p()
    g = layout.grid(params)
    front, _ = render.cards_sheet(params, g, [design(a, a)], [0] * 10, "front")
    back, _ = render.cards_sheet(params, g, [design(a, a)], [0] * 10, "back")
    gap = g.bleed + 1.5
    side_tick = (g.cuts_x[0] - gap - 1.5, g.cuts_y[1])               # left of the block, level with the first row cut
    top_tick = (g.cuts_x[1], g.cuts_y[0] - gap - 0.7)                # above the block (only 1.5 mm of room on a UK sheet)
    for point in (side_tick, top_tick):
        assert ink_near(front[0], *point) and not ink_near(back[0], *point)
    assert "FRONT" in front[0].get_text() and "BACK" in back[0].get_text()


def test_marks_never_go_nearer_the_paper_edge_than_the_printer_can_print(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, marker=False)
    params = p()
    g = layout.grid(params)
    front, _ = render.cards_sheet(params, g, [design(a, a)], [0] * 10, "front")
    for rect in (R(0, 0, 210, 2.9), R(0, 294.1, 210, 2.9), R(0, 0, 2.9, 297), R(207.1, 0, 2.9, 297)):
        pix = front[0].get_pixmap(dpi=200, clip=rect, colorspace=pymupdf.csGRAY)
        assert min(pix.samples) == 255


def test_registration_pages_put_crosses_on_corners_and_mirror_them_on_the_back():
    params = p(count=1, cols=1, rows=1)
    g = layout.grid(params)
    s = g.slots[0]
    f = render.registration_sheet(params, g, "front")
    b = render.registration_sheet(params, g, "back")
    assert colour_at(f[0], s.x, s.y) != WHITE                              # cross on the front's top-left corner
    bx, by, _ = layout.back_position(s, "long")
    assert colour_at(b[0], bx, by) != WHITE
    nudged = render.registration_sheet(params, g, "back", nudge=(4.0, 0))
    assert colour_at(nudged[0], bx, by) == WHITE and colour_at(nudged[0], bx + 4, by) != WHITE


def test_plan_sheets_are_not_mistaken_for_our_four_up_label_sheets(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, marker=False)
    params = p()
    g = layout.grid(params)
    sheet, _ = render.cards_sheet(params, g, [design(a)], [0] * 10, "front")
    dest = render.save_plan_sheet(sheet, tmp_path / "rm-plan-1-front.pdf")
    doc = pymupdf.open(dest)
    assert render.PLAN_MARK in doc.metadata["keywords"] and not core.is_own_sheet(doc, dest.name, doc[0])


def test_preview_is_a_png_and_leaves_the_printed_sheet_untouched(tmp_path):
    a = art_pdf(tmp_path / "a.pdf", RED, marker=False)
    params = p(marks=False)
    g = layout.grid(params)
    sheet, _ = render.cards_sheet(params, g, [design(a)], [0] * 10, "front")
    before = sheet[0].get_pixmap(dpi=50).samples
    png = render.preview_png(sheet, g, params, "front", dpi=40)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and sheet[0].get_pixmap(dpi=50).samples == before


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="poppler isn't installed")
@pytest.mark.parametrize("side", ["front", "back"])
def test_sheets_open_cleanly_in_a_strict_pdf_reader(tmp_path, side):
    """PyMuPDF is forgiving about a text font that was added after artwork; poppler (and maybe CUPS) is not."""
    a = art_pdf(tmp_path / "a.pdf", RED, back=GREEN)
    params = p()
    g = layout.grid(params)
    sheet, _ = render.cards_sheet(params, g, [design(a, a, back_index=1)], [0] * 10, side)
    out = tmp_path / "s.pdf"
    sheet.save(out, garbage=3, deflate=True)
    done = subprocess.run(["pdftoppm", "-r", "20", "-png", str(out), str(tmp_path / "x")], capture_output=True, text=True)
    assert done.returncode == 0 and done.stderr == ""
    reg = render.registration_sheet(params, g, side)
    reg.save(tmp_path / "r.pdf")
    done = subprocess.run(["pdftoppm", "-r", "20", "-png", str(tmp_path / "r.pdf"), str(tmp_path / "y")], capture_output=True, text=True)
    assert done.stderr == ""
