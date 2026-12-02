import copy
import math

import pytest

from rmlabels.layout import (FREE_SNAPS, MAX_ITEMS, FreeLayout, PlanError, crop_clip, free_warnings, rotated_bbox)

SAMPLE = {
    "v": 1, "margins": {"t": 5, "r": 6, "b": 7, "l": 8}, "snap": 0.5, "flip": "short", "marks": True, "grow": False,
    "items": [
        {"id": "a1", "design": 12, "side": "front", "x": 10, "y": 12.5, "w": 60, "h": 40, "rot": 30,
         "crop": {"l": 0.1, "t": 0.2, "r": 0.3, "b": 0.05}, "border": {"w": 1.5, "color": "#ff8800"}, "z": 2},
        {"id": "box_2", "design": None, "side": "back", "x": -3, "y": 100, "w": 50, "h": 20, "rot": 0,
         "crop": {"l": 0, "t": 0, "r": 0, "b": 0}, "border": {"w": 0, "color": "#000000"}, "z": -1},
    ],
}


def layout(**top):
    return FreeLayout.from_dict({**copy.deepcopy(SAMPLE), **top})


def item(**kw):
    base = copy.deepcopy(SAMPLE["items"][0])
    return {**base, **kw}


def test_round_trip_keeps_every_field():
    assert FreeLayout.from_dict(copy.deepcopy(SAMPLE)).to_dict() == SAMPLE


def test_round_trip_keeps_grow():
    d = {**copy.deepcopy(SAMPLE), "grow": True}
    lay = FreeLayout.from_dict(d)
    assert lay.grow is True and lay.to_dict() == d


def test_a_layout_saved_before_grow_existed_still_loads():
    d = copy.deepcopy(SAMPLE)
    del d["grow"]
    lay = FreeLayout.from_dict(d)
    assert lay.grow is False and lay.to_dict()["grow"] is False


def test_default_layout_is_valid_and_round_trips():
    d = FreeLayout.default()
    assert (d.margins, d.snap, d.flip, d.marks, d.grow, d.items) == ((5.0,) * 4, 1.0, "long", False, False, ())
    assert FreeLayout.from_dict(d.to_dict()) == d


@pytest.mark.parametrize("given,want", [(-90, 270), (720, 0), (360, 0), (45, 45), (-0.5, 359.5)])
def test_rotation_is_normalised(given, want):
    lay = layout(items=[item(rot=given)])
    assert lay.items[0].rot == pytest.approx(want)


@pytest.mark.parametrize("name,patch", [
    ("nan x", lambda d: d["items"][0].update(x=float("nan"))),
    ("infinite y", lambda d: d["items"][0].update(y=float("inf"))),
    ("integer too big for a float: x", lambda d: d["items"][0].update(x=10**400)),
    ("integer too big for a float: rot", lambda d: d["items"][0].update(rot=10**400)),
    ("integer too big for a float: margin", lambda d: d["margins"].update(t=10**400)),
    ("narrow width", lambda d: d["items"][0].update(w=1)),
    ("huge height", lambda d: d["items"][0].update(h=601)),
    ("string where a number goes", lambda d: d["items"][0].update(x="10")),
    ("bool where a number goes", lambda d: d["items"][0].update(w=True)),
    ("null width", lambda d: d["items"][0].update(w=None)),
    ("bad snap", lambda d: d.update(snap=2)),
    ("string snap", lambda d: d.update(snap="1")),
    ("bad flip", lambda d: d.update(flip="up")),
    ("marks not a bool", lambda d: d.update(marks="yes")),
    ("grow not a bool", lambda d: d.update(grow="yes")),
    ("grow null", lambda d: d.update(grow=None)),
    ("margin too small", lambda d: d["margins"].update(t=2)),
    ("margin missing", lambda d: d["margins"].pop("l")),
    ("margins not an object", lambda d: d.update(margins=[5, 5, 5, 5])),
    ("crop l+r too big", lambda d: d["items"][0].update(crop={"l": 0.5, "t": 0, "r": 0.5, "b": 0})),
    ("crop t+b too big", lambda d: d["items"][0].update(crop={"l": 0, "t": 0.5, "r": 0, "b": 0.5})),
    ("crop out of range", lambda d: d["items"][0].update(crop={"l": 0.95, "t": 0, "r": 0, "b": 0})),
    ("crop not an object", lambda d: d["items"][0].update(crop=3)),
    ("named colour", lambda d: d["items"][0].update(border={"w": 1, "color": "red"})),
    ("short colour", lambda d: d["items"][0].update(border={"w": 1, "color": "#fff"})),
    ("colour not a string", lambda d: d["items"][0].update(border={"w": 1, "color": 5})),
    ("border too wide", lambda d: d["items"][0].update(border={"w": 11, "color": "#000000"})),
    ("duplicate ids", lambda d: d["items"][1].update(id="a1")),
    ("id with a space", lambda d: d["items"][0].update(id="a b")),
    ("id too long", lambda d: d["items"][0].update(id="x" * 33)),
    ("id not a string", lambda d: d["items"][0].update(id=7)),
    ("missing id", lambda d: d["items"][0].pop("id")),
    ("201 items", lambda d: d.update(items=[item(id=f"i{n}") for n in range(MAX_ITEMS + 1)])),
    ("unknown design", lambda d: d["items"][0].update(design=99)),
    ("design is a string", lambda d: d["items"][0].update(design="12")),
    ("design missing", lambda d: d["items"][0].pop("design")),
    ("bad side", lambda d: d["items"][0].update(side="top")),
    ("z not whole", lambda d: d["items"][0].update(z=1.5)),
    ("item is not an object", lambda d: d["items"].append("nope")),
    ("item is null", lambda d: d["items"].append(None)),
    ("items missing", lambda d: d.pop("items")),
    ("items not a list", lambda d: d.update(items={})),
    ("version 2", lambda d: d.update(v=2)),
    ("version missing", lambda d: d.pop("v")),
])
def test_rejects_bad_input(name, patch):
    d = copy.deepcopy(SAMPLE)
    patch(d)
    with pytest.raises(PlanError):
        FreeLayout.from_dict(d, design_ids={1, 12})


@pytest.mark.parametrize("junk", [None, [], "layout", 5, [SAMPLE]])
def test_rejects_a_layout_that_is_not_an_object(junk):
    with pytest.raises(PlanError):
        FreeLayout.from_dict(junk)


def test_exactly_the_most_items_is_allowed():
    lay = layout(items=[item(id=f"i{n}") for n in range(MAX_ITEMS)])
    assert len(lay.items) == MAX_ITEMS


def test_design_ownership_is_only_checked_when_asked():
    assert FreeLayout.from_dict(copy.deepcopy(SAMPLE)).items[0].design == 12      # design_ids=None: skipped
    FreeLayout.from_dict(copy.deepcopy(SAMPLE), design_ids={12})                  # placeholder needs no design


def test_errors_name_the_item_and_the_field():
    with pytest.raises(PlanError) as e:
        layout(items=[item(w=1)])
    assert str(e.value) == "Item a1: width must be between 2 and 600."
    with pytest.raises(PlanError) as e:
        FreeLayout.from_dict(copy.deepcopy(SAMPLE), design_ids={1})
    assert str(e.value).startswith("Item a1: ")


def test_snaps_are_the_documented_set():
    assert FREE_SNAPS == (0.0, 0.5, 1.0, 5.0, 10.0)
    for s in FREE_SNAPS:
        assert layout(snap=s).snap == s


def test_rotated_bbox():
    assert rotated_bbox(0, 0, 100, 50, 0) == (0, 0, 100, 50)
    assert rotated_bbox(0, 0, 100, 50, 90) == (25, -25, 75, 75)
    x0, y0, x1, y1 = rotated_bbox(0, 0, 100, 50, 45)
    assert x1 - x0 == pytest.approx((100 + 50) / math.sqrt(2))          # ≈ 106.07
    assert (x0 + x1) / 2 == pytest.approx(50) and (y0 + y1) / 2 == pytest.approx(25)   # turns about its centre
    assert rotated_bbox(0, 0, 100, 50, 180) == (0, 0, 100, 50)
    assert rotated_bbox(0, 0, 100, 50, 270) == (25, -25, 75, 75)


def test_crop_clip():
    assert crop_clip(200, 100, (0.1, 0.2, 0.3, 0)) == (20, 20, 140, 100)
    assert crop_clip(595, 842, (0, 0, 0, 0)) == (0, 0, 595, 842)


def lay_with(*boxes, margins=5):
    items = [item(id=f"i{n}", design=d, x=x, y=y, w=w, h=h, rot=rot) for n, (d, x, y, w, h, rot) in enumerate(boxes)]
    return FreeLayout.from_dict({**copy.deepcopy(SAMPLE), "margins": dict.fromkeys("trbl", margins), "items": items})


NAMES = {1: "Logo", 2: "Poster"}


def test_warnings_nothing_to_say_inside_the_margins():
    assert free_warnings(lay_with((1, 10, 10, 50, 50, 0)), NAMES) == []
    assert free_warnings(lay_with((1, 5, 5, 200, 287, 0)), NAMES) == []     # exactly on the margins
    assert free_warnings(FreeLayout.default(), NAMES) == []


def test_warnings_unprintable_edge_beats_margin_warning():
    w = free_warnings(lay_with((1, 1, 20, 50, 50, 0)), NAMES)
    assert w == ["Logo will be cut off: the printer can't print within 3 mm of the paper's edge."]
    assert free_warnings(lay_with((1, 20, 290, 50, 50, 0)), NAMES) == w      # same for the bottom edge


def test_warnings_past_the_margins_but_printable():
    assert free_warnings(lay_with((2, 4, 20, 50, 50, 0)), NAMES) == ["Poster goes past the margins."]
    assert free_warnings(lay_with((2, 4, 20, 50, 50, 0), margins=3), NAMES) == []


def test_warnings_use_the_rotated_corners():
    # a 20 mm square 8 mm from the top is inside the 5 mm margin; turned 45° its corner reaches 8 - 4.14 = 3.86 mm
    assert free_warnings(lay_with((1, 20, 8, 20, 20, 0)), NAMES) == []
    assert free_warnings(lay_with((1, 20, 8, 20, 20, 45)), NAMES) == ["Logo goes past the margins."]
    # 6 mm from the top it would be 1.86 mm, inside the strip the printer can't reach
    assert free_warnings(lay_with((1, 20, 6, 20, 20, 0)), NAMES) == []
    assert free_warnings(lay_with((1, 20, 6, 20, 20, 45)), NAMES) == [
        "Logo will be cut off: the printer can't print within 3 mm of the paper's edge."]


def test_warnings_one_line_per_item_in_list_order():
    w = free_warnings(lay_with((1, 1, 20, 50, 50, 0), (2, 4, 100, 50, 50, 0)), NAMES)
    assert w == ["Logo will be cut off: the printer can't print within 3 mm of the paper's edge.",
                 "Poster goes past the margins."]


def test_warnings_count_empty_boxes():
    assert free_warnings(lay_with((None, 10, 10, 30, 30, 0), (None, 50, 10, 30, 30, 0)), NAMES) == [
        "2 empty box(es) won't print."]
    w = free_warnings(lay_with((1, 10, 10, 30, 30, 0), (None, 50, 10, 30, 30, 0)), NAMES)
    assert w == ["1 empty box(es) won't print."]


def test_warnings_name_an_empty_box_that_is_out_of_bounds():
    w = free_warnings(lay_with((None, 4, 20, 30, 30, 0)), NAMES)
    assert w == ["An empty box goes past the margins.", "1 empty box(es) won't print."]


def test_warnings_fall_back_when_the_design_has_no_name():
    assert free_warnings(lay_with((7, 4, 20, 50, 50, 0)), {}) == ["Design 7 goes past the margins."]
