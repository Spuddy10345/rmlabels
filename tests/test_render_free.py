import io
import shutil
import subprocess

import pymupdf
import pytest
from PIL import Image

from rmlabels import render
from rmlabels.core import MM
from rmlabels.layout import FreeLayout

RED, BLUE, GREEN, WHITE, BLACK = (255, 0, 0), (0, 0, 255), (0, 255, 0), (255, 255, 255), (0, 0, 0)
A, B, C, D = (255, 0, 0), (0, 0, 255), (0, 200, 0), (255, 255, 0)   # the four bands of bands_pdf, top to bottom


def art_pdf(path, colour, w=85, h=55, marker=False):
    """A solid-colour PDF, with a black 10 mm square in the top-left corner when `marker` so rotation shows."""
    doc = pymupdf.open()
    page = doc.new_page(width=w * MM, height=h * MM)
    page.draw_rect(page.rect, color=None, fill=tuple(v / 255 for v in colour))
    if marker:
        page.draw_rect(pymupdf.Rect(0, 0, 10 * MM, 10 * MM), color=None, fill=(0, 0, 0))
    doc.save(path)
    return str(path)


def split_pdf(path, left, right, w=85, h=55):
    doc = pymupdf.open()
    page = doc.new_page(width=w * MM, height=h * MM)
    page.draw_rect(pymupdf.Rect(0, 0, w * MM / 2, h * MM), color=None, fill=tuple(v / 255 for v in left))
    page.draw_rect(pymupdf.Rect(w * MM / 2, 0, w * MM, h * MM), color=None, fill=tuple(v / 255 for v in right))
    doc.save(path)
    return str(path)


def bands_pdf(path, size=40):
    """A square, four equal horizontal bands: A on top, then B, C, D."""
    doc = pymupdf.open()
    page = doc.new_page(width=size * MM, height=size * MM)
    for i, c in enumerate((A, B, C, D)):
        page.draw_rect(pymupdf.Rect(0, i * size * MM / 4, size * MM, (i + 1) * size * MM / 4), color=None,
                       fill=tuple(v / 255 for v in c))
    doc.save(path)
    return str(path)


def design(path, name="art"):
    return {"front_path": path, "front_index": 0, "front_name": name, "name": name}


def item(id="a", design=1, side="front", x=20, y=30, w=60, h=40, rot=0, crop=None, border=None, z=0):
    return {"id": id, "design": design, "side": side, "x": x, "y": y, "w": w, "h": h, "rot": rot,
            "crop": crop or {"l": 0, "t": 0, "r": 0, "b": 0}, "border": border or {"w": 0, "color": "#000000"}, "z": z}


def layout(*items, marks=False, flip="long"):
    return FreeLayout.from_dict({"v": 1, "margins": {"t": 5, "r": 5, "b": 5, "l": 5}, "snap": 1, "flip": flip,
                                 "marks": marks, "items": list(items)})


def colour_at(page, x_mm, y_mm):
    return page.get_pixmap(dpi=72).pixel(round(x_mm * MM), round(y_mm * MM))


def ink(page, x0=0.0, y0=0.0, x1=210.0, y1=297.0, dpi=300, below=128):
    """Is there a pixel darker than `below` (grey level) in this part of the page (mm)? Rasterised finely: a 0.25 pt
    line is about one pixel wide at 300 dpi. Only meaningful on a sheet whose artwork is white."""
    pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(x0 * MM, y0 * MM, x1 * MM, y1 * MM), colorspace=pymupdf.csGRAY)
    mask = Image.frombytes("L", (pix.width, pix.height), pix.samples).point(lambda v: 255 if v < below else 0)
    return mask.getbbox() is not None


def mark_at(page, x, y, r=0.35):
    """A mark (at 600 dpi, where the line is 2 px wide) within r mm of this point."""
    return ink(page, x - r, y - r, x + r, y + r, dpi=600)


def test_art_lands_where_the_box_says(tmp_path):
    red = art_pdf(tmp_path / "r.pdf", RED)
    sheet, warn = render.free_sheet(layout(item(x=20, y=30, w=60, h=40)), {1: design(red)}, "front")
    page = sheet[0]
    assert warn == [] and len(sheet) == 1
    assert colour_at(page, 50, 50) == RED
    assert colour_at(page, 15, 25) == WHITE
    assert colour_at(page, 85, 75) == WHITE


@pytest.mark.parametrize("rot, dx, dy", [(90, 20, -45), (270, -20, 45), (180, 45, 20), (30, -28.97, -39.82)])
def test_rotation_is_clockwise_like_the_editor(tmp_path, rot, dx, dy):
    """Art 100×50 with its marker top-left, box centred at (105, 100). The marker's centre is (-45, -20) from the centre;
    turning that clockwise on a y-down page gives (dx, dy)."""
    art = art_pdf(tmp_path / "m.pdf", RED, w=100, h=50, marker=True)
    sheet, _ = render.free_sheet(layout(item(x=55, y=75, w=100, h=50, rot=rot)), {1: design(art)}, "front")
    page = sheet[0]
    assert colour_at(page, 105 + dx, 100 + dy) == BLACK
    assert colour_at(page, 105 - dx, 100 - dy) == RED        # the opposite corner is plain art


def test_crop_removes_that_part_of_the_art(tmp_path):
    art = split_pdf(tmp_path / "s.pdf", RED, BLUE)
    sheet, _ = render.free_sheet(layout(item(crop={"l": 0.5, "t": 0, "r": 0, "b": 0})), {1: design(art)}, "front")
    page = sheet[0]
    for x, y in ((21, 31), (50, 50), (79, 69), (21, 69), (79, 31)):
        assert colour_at(page, x, y) == BLUE


@pytest.mark.parametrize("rot", [30, 90, 200])
def test_crop_and_rotation_together(tmp_path, rot):
    """Art 80×40, red on its left half and blue on its right. Cropping a quarter off the left leaves 60×40 (red for the
    first third, blue after), the box's own shape, so nothing more is cut. Turned clockwise about the box's centre
    (50, 50), red must sit at the turned left of the box, blue at the turned right, and nothing outside the turned
    box: not the cropped-off red either, which would land just past the box's left end."""
    import math
    art = split_pdf(tmp_path / "s.pdf", RED, BLUE, w=80, h=40)
    sheet, _ = render.free_sheet(layout(item(x=20, y=30, w=60, h=40, rot=rot, crop={"l": 0.25, "t": 0, "r": 0, "b": 0})),
                                 {1: design(art)}, "front")
    page = sheet[0]
    a = math.radians(rot)

    def at(u, v):   # a point (u, v) mm from the box's centre in the box's own frame, on the sheet
        return colour_at(page, 50 + u * math.cos(a) - v * math.sin(a), 50 + u * math.sin(a) + v * math.cos(a))

    for u, v in ((-20, 0), (-25, -15), (-15, 15)):
        assert at(u, v) == RED, (u, v)
    for u, v in ((0, 0), (25, -15), (20, 15), (-5, 10)):
        assert at(u, v) == BLUE, (u, v)
    for u, v in ((-40, 0), (-34, 0), (34, 0), (0, 24), (0, -24), (-40, 15)):
        assert at(u, v) == WHITE, (u, v)


def test_cover_fit_never_stretches(tmp_path):
    art = bands_pdf(tmp_path / "b.pdf")                      # square art in a 2:1 box: top and bottom quarters are cut
    sheet, _ = render.free_sheet(layout(item(x=20, y=30, w=60, h=30)), {1: design(art)}, "front")
    page = sheet[0]
    seen = {colour_at(page, x, y) for x in (22, 50, 78) for y in range(31, 60, 2)}
    assert seen == {B, C}
    assert colour_at(page, 50, 35) == B and colour_at(page, 50, 55) == C
    assert colour_at(page, 50, 28) == WHITE and colour_at(page, 50, 62) == WHITE


def test_border_is_drawn_round_the_box(tmp_path):
    red = art_pdf(tmp_path / "r.pdf", RED)
    border = {"w": 1, "color": "#00ff00"}
    sheet, _ = render.free_sheet(layout(item(x=20, y=30, w=60, h=40, border=border)), {1: design(red)}, "front")
    page = sheet[0]
    for x, y in ((50, 30), (50, 70), (20, 50), (80, 50)):
        assert colour_at(page, x, y) == GREEN
    assert colour_at(page, 50, 50) == RED


def test_border_follows_a_rotated_box(tmp_path):
    red = art_pdf(tmp_path / "r.pdf", RED)
    border = {"w": 1, "color": "#00ff00"}
    # 60×40 turned 90°: the box becomes 40 wide × 60 tall about the centre (50, 50)
    sheet, _ = render.free_sheet(layout(item(x=20, y=30, w=60, h=40, rot=90, border=border)), {1: design(red)}, "front")
    page = sheet[0]
    for x, y in ((50, 20), (50, 80), (30, 50), (70, 50)):
        assert colour_at(page, x, y) == GREEN
    assert colour_at(page, 20, 50) == WHITE and colour_at(page, 50, 50) == RED


def test_back_only_draws_back_items_and_takes_the_nudge(tmp_path):
    red, blue = art_pdf(tmp_path / "r.pdf", RED), art_pdf(tmp_path / "b.pdf", BLUE)
    lay = layout(item("f", design=1, side="front", x=100, y=100, w=40, h=40), item("k", design=2, side="back"))
    ds = {1: design(red), 2: design(blue)}
    back, _ = render.free_sheet(lay, ds, "back", nudge=(2.0, 0.0))
    assert colour_at(back[0], 120, 120) == WHITE             # the front item isn't on the back
    assert colour_at(back[0], 20.5, 50) == WHITE and colour_at(back[0], 23.5, 50) == BLUE
    assert colour_at(back[0], 81, 50) == BLUE and colour_at(back[0], 83.5, 50) == WHITE
    plain, _ = render.free_sheet(lay, ds, "back")
    assert colour_at(plain[0], 20.5, 50) == BLUE
    front, _ = render.free_sheet(lay, ds, "front", nudge=(2.0, 0.0))     # the nudge is for the back only
    assert colour_at(front[0], 100.5, 120) == RED and colour_at(front[0], 50, 50) == WHITE


def test_placeholders_and_unreadable_art_are_skipped_with_warnings(tmp_path):
    red = art_pdf(tmp_path / "r.pdf", RED)
    lay = layout(item("p", design=None, x=10, y=10, w=30, h=30),
                 item("m", design=2, x=20, y=100, w=40, h=40),
                 item("n", design=3, x=100, y=100, w=40, h=40),
                 item("ok", design=1, x=20, y=200, w=40, h=40))
    ds = {1: design(red), 2: design(str(tmp_path / "gone.pdf"), "Gone"), 3: design(str(tmp_path / "bad.pdf"), "Bad")}
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf at all")
    sheet, warn = render.free_sheet(lay, ds, "front")
    page = sheet[0]
    assert warn == ["Couldn't read Gone: the file is missing", f"Couldn't read Bad: {warn[1].split(': ', 1)[1]}"]
    assert warn[1].split(": ", 1)[1] != ""
    assert colour_at(page, 25, 25) == WHITE                 # placeholder: nothing printed
    assert colour_at(page, 40, 120) == WHITE and colour_at(page, 120, 120) == WHITE
    assert colour_at(page, 40, 220) == RED                  # the good item is unaffected


def test_a_design_that_is_gone_from_the_plan_warns_instead_of_crashing(tmp_path):
    sheet, warn = render.free_sheet(layout(item(design=9)), {}, "front")
    assert len(warn) == 1 and warn[0].startswith("Couldn't read ") and colour_at(sheet[0], 50, 50) == WHITE


def test_the_same_file_is_opened_once_and_z_order_decides_who_is_on_top(tmp_path):
    red, blue = art_pdf(tmp_path / "r.pdf", RED), art_pdf(tmp_path / "b.pdf", BLUE)
    lay = layout(item("top", design=1, x=20, y=30, w=60, h=40, z=5), item("under", design=2, x=40, y=40, w=60, h=40, z=1))
    sheet, _ = render.free_sheet(lay, {1: design(red), 2: design(blue)}, "front")
    assert colour_at(sheet[0], 50, 50) == RED               # overlap: z 5 above z 1 although listed first
    assert colour_at(sheet[0], 95, 75) == BLUE


def test_cut_marks_sit_outside_items_and_off_the_paper_edge(tmp_path):
    art = art_pdf(tmp_path / "w.pdf", WHITE)                # white art, so every dark pixel is a mark
    sheet, warn = render.free_sheet(layout(item(x=20, y=30, w=60, h=40), marks=True), {1: design(art)}, "front")
    page = sheet[0]
    assert warn == []
    for x, y in ((18, 30), (20, 28), (82, 70), (80, 72), (18, 70), (82, 30), (20, 72), (80, 28)):
        assert mark_at(page, x, y), (x, y)                  # 2 mm out from each corner, along the box's edge lines
    assert not mark_at(page, 20.5, 30, 0.3) and not mark_at(page, 20, 29.5, 0.3)    # nothing within 1 mm of the corner
    assert not mark_at(page, 15.5, 30, 0.3) and not mark_at(page, 20, 25.5, 0.3)    # ticks stop 4 mm out
    assert not ink(page, 20.6, 30.6, 79.4, 69.4, dpi=600)                           # nothing inside the box
    assert not mark_at(page, 18, 28, 0.5)                                           # and no tick off the diagonal

    edge = render.free_sheet(layout(item(x=2, y=2, w=30, h=20), marks=True), {1: design(art)}, "front")[0][0]
    assert mark_at(edge, 34, 22) and mark_at(edge, 32, 24)                          # ticks that are clear of the strip stay
    assert not mark_at(edge, 34, 2) and not mark_at(edge, 2, 24)                    # the ones in the printer's dead strip go
    for strip in ((0, 0, 210, 3), (0, 294, 210, 297), (0, 0, 3, 297), (207, 0, 210, 297)):
        assert not ink(edge, *strip, dpi=600, below=250), strip                     # not a trace within 3 mm of the edge


def test_a_tick_that_crosses_the_dead_strip_is_cut_short(tmp_path):
    art = art_pdf(tmp_path / "w.pdf", WHITE)
    # corner at x = 5: the left tick would run 4..1 mm out from it, i.e. x = 1..4; only x = 3..4 is clear of the strip
    page = render.free_sheet(layout(item(x=5, y=50, w=30, h=20), marks=True), {1: design(art)}, "front")[0][0]
    assert mark_at(page, 3.5, 50, 0.2)
    assert not ink(page, 0, 49, 2.9, 51, dpi=600, below=250)


def test_marks_are_front_only_and_off_unless_asked_for(tmp_path):
    art = art_pdf(tmp_path / "w.pdf", WHITE)
    ds = {1: design(art)}
    assert not ink(render.free_sheet(layout(item(side="back"), marks=True), ds, "back")[0][0], below=250)
    assert not ink(render.free_sheet(layout(item(), marks=False), ds, "front")[0][0], below=250)
    assert not ink(render.free_sheet(layout(item(design=None), marks=True), ds, "front")[0][0], below=250)


def test_rotated_items_get_marks_on_their_rotated_bounding_box(tmp_path):
    art = art_pdf(tmp_path / "w.pdf", WHITE)
    # 60×40 turned 90° is a 40×60 box centred (50, 50): x 30..70, y 20..80
    page = render.free_sheet(layout(item(x=20, y=30, w=60, h=40, rot=90), marks=True), {1: design(art)}, "front")[0][0]
    assert mark_at(page, 28, 20) and mark_at(page, 72, 80) and mark_at(page, 30, 18) and mark_at(page, 70, 82)


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="poppler isn't installed")
@pytest.mark.parametrize("side", ["front", "back"])
def test_free_sheets_open_cleanly_in_a_strict_pdf_reader(tmp_path, side):
    art = art_pdf(tmp_path / "a.pdf", RED, marker=True)
    lay = layout(item("f", side="front", rot=30, border={"w": 0.5, "color": "#112233"}), item("b", side="back", rot=90), marks=True)
    sheet, _ = render.free_sheet(lay, {1: design(art)}, side)
    out = tmp_path / "s.pdf"
    sheet.save(out, garbage=3, deflate=True)
    done = subprocess.run(["pdftoppm", "-r", "20", "-png", str(out), str(tmp_path / "x")], capture_output=True, text=True)
    assert done.returncode == 0 and done.stderr == ""


def test_preview_png_draws_guides_on_a_copy(tmp_path):
    red = art_pdf(tmp_path / "r.pdf", RED)
    lay = layout(item(x=60, y=100, w=40, h=40), item("q", design=None, x=20, y=200, w=40, h=30),
                 item("p", design=None, x=110, y=100, w=40, h=40, rot=45))
    sheet, _ = render.free_sheet(lay, {1: design(red)}, "front")
    page = sheet[0]
    before_draw, before_px = len(page.get_drawings()), page.get_pixmap(dpi=50).samples
    png = render.free_preview_png(sheet, lay, "front", dpi=100)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(page.get_drawings()) == before_draw and page.get_pixmap(dpi=50).samples == before_px   # the sheet is untouched

    img = Image.open(io.BytesIO(png)).convert("RGB")
    k = 100 / 25.4

    def row(y_mm, x0_mm, x1_mm):
        """Along a horizontal line, the strongest-coloured pixel in each column (a thin line is anti-aliased across rows)."""
        cy = round(y_mm * k)
        return [max((img.getpixel((round(x * k), cy + d)) for d in (-1, 0, 1)), key=lambda p: max(p) - min(p))
                for x in (x0_mm + i * 0.2 for i in range(int((x1_mm - x0_mm) / 0.2)))]

    def reddish(p):
        return p[0] - max(p[1], p[2]) > 60

    def bluish(p):
        return p[2] - p[0] > 60

    def greyish(p):
        return abs(p[0] - p[1]) < 20 and abs(p[1] - p[2]) < 20 and 80 < p[0] < 215

    red_run = row(3.0, 20, 190)                      # the printable limit: dashed, so some red and some gaps
    assert any(reddish(p) for p in red_run) and any(not reddish(p) for p in red_run)
    blue_run = row(5.0, 20, 190)                     # the 5 mm margin
    assert any(bluish(p) for p in blue_run) and any(not bluish(p) for p in blue_run)
    # the placeholder's rotated outline: a 40×40 box turned 45° has its top corner 28.3 mm above its centre (130, 120)
    grey = [img.getpixel((round(x * k), round(y * k))) for x in (129 + i * 0.1 for i in range(21)) for y in (91.2 + j * 0.1 for j in range(21))]
    assert any(greyish(p) for p in grey)
    # the first placeholder (0°, x 20..60, y 200..230) is closed too: its left edge, the one an open polygon would miss
    left = [max((img.getpixel((round(20 * k) + d, round(y * k))) for d in (-1, 0, 1)), key=lambda p: max(p) - min(p))
            for y in (200 + i * 0.2 for i in range(150))]
    assert any(greyish(p) for p in left)
