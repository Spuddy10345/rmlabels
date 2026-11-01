import pytest

from rmlabels import layout
from rmlabels.layout import CardParams, PlanError, SHEET_H, SHEET_W


def params(**kw):
    return CardParams.from_form({**CardParams().to_dict(), **kw})


def test_uk_cards_fit_ten_to_a_sheet_in_two_columns_of_five():
    g = layout.grid(params())
    assert (g.cols, g.rows, len(g.slots)) == (2, 5, 10)
    assert g.n_cuts == 9 and len(g.cuts_x) == 3 and len(g.cuts_y) == 6   # 2 trims + 1 gap across; 2 trims + 4 gaps down
    assert g.bleed == 1.0 and (g.card_w, g.card_h) == (85.0, 55.0)


def test_block_is_centred_and_inside_the_margin():
    g = layout.grid(params())
    first, last = g.slots[0], g.slots[-1]
    assert first.x - (SHEET_W - (last.x + last.w)) == pytest.approx(0)       # same space left and right
    assert first.y - (SHEET_H - (last.y + last.h)) == pytest.approx(0)       # and top and bottom
    assert first.x - g.bleed >= 3 and first.y - g.bleed >= 3


def test_cuts_run_through_the_middle_of_each_gap():
    g = layout.grid(params(gutter=4))
    a, b = g.slots[0], g.slots[1]                                            # neighbours across
    assert g.cuts_x[1] == pytest.approx((a.x + a.w + b.x) / 2)
    assert g.cuts_x[0] == pytest.approx(a.x) and g.cuts_x[-1] == pytest.approx(b.x + b.w)
    assert g.bleed == 2.0


def test_zero_gap_cuts_on_the_shared_edge_and_bleed_is_nil():
    g = layout.grid(params(gutter=0))
    assert g.bleed == 0 and g.cuts_x[1] == pytest.approx(g.slots[0].x + g.slots[0].w) == pytest.approx(g.slots[1].x)


def test_other_sizes_and_custom():
    assert len(layout.grid(params(size="us")).slots) == 10                   # 88.9 × 50.8: 2 × 5 (6 rows would need 6×52.8 > 291)
    assert len(layout.grid(params(size="custom", card_w=60, card_h=40)).slots) == 3 * 6
    with pytest.raises(PlanError, match="doesn't fit"):
        layout.grid(params(size="custom", card_w=180, card_h=100, margin=20))


def test_fewer_cards_than_the_grid_holds_only_cuts_what_it_uses():
    g = layout.grid(params(count=3))
    assert len(g.slots) == 3 and (g.cols, g.rows) == (2, 5)
    assert len(g.cuts_x) == 3 and len(g.cuts_y) == 3                        # two rows used: 2 trims + 1 gap
    full = layout.grid(params())
    assert g.n_cuts < full.n_cuts


def test_grid_overrides_are_checked_against_what_fits():
    g = layout.grid(params(cols=1, rows=3))
    assert (g.cols, g.rows, len(g.slots)) == (1, 3, 3)
    with pytest.raises(PlanError, match="At most 2 across and 5 down"):
        layout.grid(params(cols=3))


@pytest.mark.parametrize("copies, n, expected", [
    ([0], 10, [0] * 10),                          # one design on auto fills the sheet
    ([5, 5], 10, [0] * 5 + [1] * 5),
    ([0, 0], 10, [0] * 5 + [1] * 5),              # autos share evenly
    ([0, 0], 9, [0] * 5 + [1] * 4),               # the first auto gets the odd one
    ([3, 0], 10, [0] * 3 + [1] * 7),              # fixed first, auto takes the rest
    ([2, 2], 10, [0] * 8 + [1] * 2),              # all fixed and slots spare: the first design repeats to fill
    ([4, 4], 6, [0] * 4 + [1] * 2),               # more copies than slots: dropped
    ([], 10, []),
])
def test_assign(copies, n, expected):
    assert layout.assign(copies, n) == expected


@pytest.mark.parametrize("flip", ["long", "short"])
def test_the_back_card_sits_exactly_behind_the_front_one(flip):
    """Turning the back page's position back into front-page space must land on the front card's centre."""
    g = layout.grid(params())
    for s in g.slots:
        x, y, rot = layout.back_position(s, flip)
        cx, cy = x + s.w / 2, y + s.h / 2                                  # centre on the back page
        # the paper is mirrored when turned over, so mirror the point back
        fx, fy = (SHEET_W - cx, cy) if flip == "long" else (cx, SHEET_H - cy)
        assert (fx, fy) == pytest.approx((s.x + s.w / 2, s.y + s.h / 2))
        assert rot == (0 if flip == "long" else 180)


@pytest.mark.parametrize("flip", ["long", "short"])
def test_mirroring_twice_is_the_identity(flip):
    s = layout.grid(params(size="custom", card_w=47, card_h=33, margin=11)).slots[3]
    x, y, _ = layout.back_position(s, flip)
    again = layout.back_position(layout.Slot(0, 0, 0, x, y, s.w, s.h), flip)
    assert again[:2] == pytest.approx((s.x, s.y))


def test_nudge_moves_the_whole_back_page():
    s = layout.grid(params()).slots[0]
    x, y, _ = layout.back_position(s, "long")
    nx, ny, _ = layout.back_position(s, "long", 0.4, -0.2)
    assert (nx - x, ny - y) == pytest.approx((0.4, -0.2))


def test_cut_list_is_ordered_and_numbered():
    cuts = layout.cut_lines(layout.grid(params()))
    assert [c["n"] for c in cuts] == list(range(1, 10))
    assert [c["axis"] for c in cuts] == ["vertical"] * 3 + ["horizontal"] * 6
    assert all(a["at"] < b["at"] for a, b in zip(cuts[:3], cuts[1:3])) and cuts[0]["at"] == pytest.approx(19.0, abs=0.1)


@pytest.mark.parametrize("field, value", [
    ("gutter", "nan"), ("gutter", "inf"), ("gutter", "-1"), ("gutter", "21"), ("gutter", "wide"),
    ("margin", "2"), ("card_w", "5"), ("cols", "30"), ("count", "-1"), ("flip", "diagonal"), ("fit", "stretch"), ("size", "huge"),
])
def test_bad_numbers_are_refused_with_a_reason(field, value):
    with pytest.raises(PlanError):
        CardParams.from_form({field: value})


def test_params_round_trip_and_survive_junk_in_storage():
    p = params(gutter=3.5, size="custom", card_w=70, count=4, marks=False, flip="short")
    assert CardParams.from_dict(p.to_dict()) == p
    assert CardParams.from_dict({"gutter": "banana"}) == CardParams()      # a damaged saved plan still opens
    assert CardParams.from_dict(None) == CardParams()
