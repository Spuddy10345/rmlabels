"""Routes for the Cards tab (and, further down, Freeform): saved plans, their artwork, sheet previews and printing.

Mounted by web.py, which owns the locks, templates and error handling this borrows (ENGINE guards every pymupdf
call; PRINT_LOCK serialises printing). A plan is saved as soon as it exists, so a front printed today can have its
back printed tomorrow from exactly the same layout.
"""
from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pymupdf
from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as HTTPError

from . import core, layout, plans, render, sheets, store, web as W
from .config import CONFIG
from .inputs import ACCEPT, art_to_pdf, is_supported, open_source
from .layout import CardParams, PlanError

log = logging.getLogger("rmlabels.web")
router = APIRouter()
MAX_DESIGNS = 40          # per plan; a sheet only holds a few dozen cards anyway
MAX_PAGES = 40            # per uploaded file
_thumbs: dict[tuple, bytes] = {}      # (file, page, dpi) → PNG of the artwork, for the designs list
_previews: dict[tuple, bytes] = {}    # (plan token, side, dpi) → PNG of a sheet
_sheets: dict[tuple, object] = {}     # (file sha, page) → the grid of cards on it (sheets.SheetGrid) or None
_overlays: dict[tuple, bytes] = {}    # (file sha, page, grid, layout, side) → PNG of a page with its grid drawn on
KEEP = 24
KEEP_SHEETS = 64
EXTRA_PARAMS = ("shared_back", "whole", "review", "sheet_suggest")   # plan params kept apart from the card settings


def go(request: Request, url: str):
    """Send the browser somewhere else: htmx needs a header, a plain form needs a redirect."""
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


# ── state ─────────────────────────────────────────────────────────────────────
def calibration(db) -> dict:
    """The saved back-page nudge in mm (this printer's feed error), + right / down."""
    c = store.get_setting(db, "plan_cal", {})
    try:
        return {"back_dx": float(c.get("back_dx", 0.0)), "back_dy": float(c.get("back_dy", 0.0))}
    except (TypeError, ValueError):
        return {"back_dx": 0.0, "back_dy": 0.0}


def get_plan(db, pid: int, mode: str) -> dict:
    plan = plans.get(db, pid)
    if not plan or plan["mode"] != mode or plan["archived"]:
        raise HTTPError(404)
    return plan


def card_state(db, plan: dict) -> SimpleNamespace:
    """Everything the page and the sheets are built from, worked out once."""
    p = CardParams.from_dict(plan["params"])
    designs = plans.designs(db, plan["id"])
    cal = calibration(db)
    try:
        g, problem = layout.grid(p), None
    except PlanError as e:
        g, problem = None, str(e)
    assigned = layout.assign([d["copies"] for d in designs], len(g.slots)) if g else []
    shared_back = plan["params"].get("shared_back")
    return SimpleNamespace(plan=plan, p=p, g=g, problem=problem, designs=designs, assigned=assigned, cal=cal,
                           shared_back=shared_back, nudge=(cal["back_dx"], cal["back_dy"]),
                           token=plans.token(plan, designs, extra=cal))


def save_params(db, plan: dict, p: CardParams, drop: tuple[str, ...] = ()):
    """Store new card settings, keeping what else the plan holds (its shared back, the sheets it was told to leave
    whole, an open split review, a layout on offer), less anything in `drop`."""
    extras = {k: plan["params"][k] for k in EXTRA_PARAMS if k not in drop and plan["params"].get(k) not in (None, [], {})}
    plans.set_params(db, plan["id"], {**p.to_dict(), **extras})


def set_extra(db, plan: dict, key: str, value):
    """Set (or with None, remove) one of the plan's EXTRA_PARAMS."""
    params = {k: v for k, v in plan["params"].items() if k != key}
    if value not in (None, [], {}):
        params[key] = value
    plans.set_params(db, plan["id"], params)
    plan["params"] = params


def stage(progress: dict) -> str:
    """Where the plan is in its life: nothing printed, front done and the sheet needs turning over, or finished."""
    front, back = progress.get("front", 0), progress.get("back", 0)
    return "front" if not front else ("flip" if back < front else "done")


def locked(plan: dict) -> str | None:
    """Why the layout can't change right now: with the fronts printed and the backs still to do, any change to
    which card goes where would stop the two sides matching."""
    if stage(plan["progress"]) == "flip":
        return "The front is already printed, so the layout is locked until the back is done. Press Start again to change it."
    return None


def build_sheet(st: SimpleNamespace, side: str):
    """(document, warnings) for one side; call with ENGINE held."""
    return render.cards_sheet(st.p, st.g, st.designs, st.assigned, side, st.shared_back, st.nudge)


def panel(request: Request, db, plan: dict, message: str | None = None, error: bool = False, status: int = 200,
          chip: dict | None = None, override: dict | None = None):
    """The part of the Cards page below the settings. `override` is {design id: the split form's fields} while
    the user is adjusting a sheet's grid by hand."""
    st = card_state(db, plan)
    st.reviews = reviews(plan, st.designs, override or {})
    n_cards = len(st.g.slots) if st.g else 0
    uncovered = sum(1 for i in st.assigned if not (st.designs[i]["back_path"] or st.shared_back))
    return W.templates.TemplateResponse(request, "_cards_panel.html", {
        "plan": plan, "st": st, "g": st.g, "p": st.p, "n_cards": n_cards, "counts": Counter(st.assigned), "cuts": layout.cut_lines(st.g) if st.g else [],
        "used_designs": len(set(st.assigned)), "no_back": uncovered, "stage": stage(plan["progress"]),
        "message": message, "error": error, "chip": chip, "version": st.token,
        "flip_text": FLIP_TEXT[st.p.flip], "back_layouts": BACK_LAYOUTS, "reviewing": {r.d["id"] for r in st.reviews},
    }, status_code=status)


FLIP_TEXT = {
    "long": "Turn the sheet over like a page of a book: left edge to right edge, with the top edge staying at the top. "
            "Load it the same way as before, blank side up.",
    "short": "Turn the sheet over top to bottom, like a wall calendar, so the top edge becomes the bottom. "
             "Load it the same way as before, blank side up.",
}


# ── pages ─────────────────────────────────────────────────────────────────────
def cards_page(request: Request, db, plan: dict, note: str | None = None, info: str | None = None):
    plans.touch(db, plan["id"])  # reopening an older plan makes it the one the tab comes back to
    html = panel(request, db, plan).body.decode()
    return W.templates.TemplateResponse(request, "cards.html", {
        "plan": plan, "p": CardParams.from_dict(plan["params"]), "sizes": layout.CARD_SIZES, "accept": ACCEPT,
        "panel": html, "recent": plans.recent(db, "cards"), "cal": calibration(db),
        "chip": W.recent_job_chip(db), "shared_back": plan["params"].get("shared_back"),
        "note": W.clean_note(note), "info": W.clean_note(info),
    })


@router.get("/cards", response_class=HTMLResponse)
def cards(request: Request, db: sqlite3.Connection = Depends(W.get_db)):
    return cards_page(request, db, plans.current(db, "cards", "Business cards", CardParams().to_dict()))


@router.get("/cards/{pid}", response_class=HTMLResponse)
def cards_open(request: Request, pid: int, note: str | None = None, info: str | None = None,
               db: sqlite3.Connection = Depends(W.get_db)):
    return cards_page(request, db, get_plan(db, pid, "cards"), note, info)


@router.post("/cards/new")
def cards_new(request: Request, db: sqlite3.Connection = Depends(W.get_db)):
    pid = plans.create(db, "cards", f"Cards {dt.datetime.now():%d %b %H:%M}", CardParams().to_dict())
    return go(request, f"/cards/{pid}")


@router.post("/cards/{pid}/rename")
def cards_rename(pid: int, name: str = Form(""), db: sqlite3.Connection = Depends(W.get_db)):
    get_plan(db, pid, "cards")
    plans.rename(db, pid, name)
    return Response(status_code=204)


@router.post("/cards/{pid}/archive")
def cards_archive(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Put the plan away (its artwork and prints stay) and start from a fresh one."""
    get_plan(db, pid, "cards")
    plans.archive(db, pid)
    return go(request, "/cards")


# ── artwork ───────────────────────────────────────────────────────────────────
def read_art(f: UploadFile):
    """(name, data, document) for an uploaded card file, or raises PlanError saying why not."""
    name = f.filename or "upload"
    if not is_supported(name):
        raise PlanError(f"{name} isn't a PDF or image.")
    data = f.file.read(W.MAX_UPLOAD + 1)
    if len(data) > W.MAX_UPLOAD:
        raise PlanError(f"{name} is over the {W.MAX_UPLOAD // 2**20} MB limit.")
    try:
        doc = open_source(name, data=data, image=art_to_pdf)[1]
    except ValueError as e:
        raise PlanError(f"{name}: {e}") from None
    if doc.page_count > MAX_PAGES:
        doc.close()
        raise PlanError(f"{name} has {doc.page_count} pages; the limit is {MAX_PAGES}.")
    return name, data, doc


def art_ref(name: str, data: bytes, index: int) -> dict:
    sha, path = store.save_file(name, data)
    return {"sha": sha, "path": str(path), "index": index, "name": name}


def stored_designs(ref: dict, designs_of) -> list[tuple[str, dict, dict | None]] | None:
    """[(name, front, back or None)] for a file already kept in FILES (ref is its {"sha", "path", "name"}), split into
    designs the way that tab's upload does: designs_of is render.designs_in for Cards, web_free.designs_in for Freeform.
    None if the file has gone or can't be read."""
    if not ref.get("path"):
        return None
    try:
        with W.ENGINE:
            doc = render.open_art(ref["path"])
            try:
                found = designs_of(ref["name"], doc)
            finally:
                doc.close()
    except (ValueError, RuntimeError, OSError):
        return None
    return [(label, {**ref, "index": front}, {**ref, "index": back} if back is not None else None) for label, front, back in found]


def start_plan(db, mode: str, name: str, params: dict, found: list[tuple[str, dict, dict | None]]) -> tuple[int | None, int]:
    """A new plan holding these designs, as (plan id, how many were left out over MAX_DESIGNS). The same page twice is
    added once. With no designs no plan is made (id None): an empty plan would only be clutter."""
    seen, keep = set(), []
    for label, front, back in found:
        if (front["sha"], front["index"]) not in seen:
            seen.add((front["sha"], front["index"]))
            keep.append((label, front, back))
    if not keep:
        return None, 0
    pid = plans.create(db, mode, name, params)
    for label, front, back in keep[:MAX_DESIGNS]:
        plans.add_design(db, pid, label, front, back)
    return pid, max(0, len(keep) - MAX_DESIGNS)


@router.post("/cards/{pid}/upload", response_class=HTMLResponse)
def cards_upload(request: Request, pid: int, files: list[UploadFile] = [], db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    files = [f for f in files if f.filename]
    if not files:
        return panel(request, db, plan, "Choose a file first.", True)
    if why := locked(plan):
        return panel(request, db, plan, why, True)
    added, skipped, sheet_hints = [], [], []
    for f in files:
        try:
            with W.ENGINE:
                name, data, doc = read_art(f)
                found = render.designs_in(name, doc)
                doc.close()
            have = {(d["front_sha"], d["front_index"]) for d in plans.designs(db, pid)}
            ref = art_ref(name, data, 0)
            for label, front, back in found:
                if len(plans.designs(db, pid)) >= MAX_DESIGNS:
                    raise PlanError(f"A plan holds at most {MAX_DESIGNS} designs.")
                if (ref["sha"], front) in have:
                    skipped.append(f"{label} (already added)")
                    continue
                plans.add_design(db, pid, label, {**ref, "index": front}, {**ref, "index": back} if back is not None else None)
                added.append(label + (" (front and back)" if back is not None else ""))
                if (g := sheet_of(ref["path"], ref["sha"], front)) is not None:
                    sheet_hints.append(f"{label} looks like {g.n} cards on one sheet")
        except PlanError as e:
            skipped.append(str(e))
    msg = (f"Added {', '.join(added)}." if added else "Nothing new added.") + (" Skipped: " + "; ".join(skipped) if skipped else "")
    if sheet_hints:
        msg += " " + "; ".join(sheet_hints) + ": check the split below."
    return panel(request, db, plans.get(db, pid), msg, error=bool(skipped) and not added)


def one_page(f: UploadFile) -> dict:
    """An uploaded back: its first page."""
    with W.ENGINE:
        name, data, doc = read_art(f)
        doc.close()
    return art_ref(name, data, 0)


@router.post("/cards/{pid}/back", response_class=HTMLResponse)
def cards_shared_back(request: Request, pid: int, file: UploadFile | None = None, db: sqlite3.Connection = Depends(W.get_db)):
    """One back for every design that hasn't got its own (a logo, say)."""
    plan = get_plan(db, pid, "cards")
    if not file or not file.filename:
        return panel(request, db, plan, "Choose a file first.", True)
    try:
        ref = one_page(file)
    except PlanError as e:
        return panel(request, db, plan, str(e), True)
    plans.set_params(db, pid, {**plan["params"], "shared_back": ref})
    return panel(request, db, plans.get(db, pid), f"{ref['name']} will be the back of every card without its own back.")


@router.post("/cards/{pid}/back/remove", response_class=HTMLResponse)
def cards_shared_back_remove(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    plans.set_params(db, pid, {k: v for k, v in plan["params"].items() if k != "shared_back"})
    return panel(request, db, plans.get(db, pid), "Removed the shared back.")


def get_design(db, pid: int, did: int) -> dict:
    d = plans.get_design(db, did, plan_id=pid)
    if not d:
        raise HTTPError(404)
    return d


@router.post("/cards/{pid}/designs/{did}/copies", response_class=HTMLResponse)
def design_copies(request: Request, pid: int, did: int, copies: str = Form("0"), db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    if why := locked(plan):
        return panel(request, db, plan, why, True)
    try:
        n = layout.whole(copies, "Copies", 0, 200)
    except PlanError as e:
        return panel(request, db, plan, str(e), True)
    plans.set_copies(db, did, n)
    return panel(request, db, plans.get(db, pid))


@router.post("/cards/{pid}/designs/{did}/back", response_class=HTMLResponse)
def design_back(request: Request, pid: int, did: int, file: UploadFile | None = None, db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    if not file or not file.filename:
        return panel(request, db, plan, "Choose a file first.", True)
    try:
        plans.set_back(db, did, one_page(file))
    except PlanError as e:
        return panel(request, db, plan, str(e), True)
    return panel(request, db, plans.get(db, pid), "Back added.")


@router.post("/cards/{pid}/designs/{did}/back/remove", response_class=HTMLResponse)
def design_back_remove(request: Request, pid: int, did: int, db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    plans.set_back(db, did, None)
    return panel(request, db, plan)


@router.post("/cards/{pid}/designs/{did}/swap", response_class=HTMLResponse)
def design_swap(request: Request, pid: int, did: int, db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    if why := locked(plan):
        return panel(request, db, plan, why, True)
    ok = plans.swap_sides(db, did)
    return panel(request, db, plan, "Swapped front and back." if ok else "That card has no back to swap with.", not ok)


@router.post("/cards/{pid}/designs/{did}/remove", response_class=HTMLResponse)
def design_remove(request: Request, pid: int, did: int, db: sqlite3.Connection = Depends(W.get_db)):
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    if why := locked(plan):
        return panel(request, db, plan, why, True)
    plans.remove_design(db, did)
    return panel(request, db, plan, "Removed.")


@router.get("/cards/{pid}/art/{did}/{side}.png")
def design_thumb(pid: int, did: int, side: str, db: sqlite3.Connection = Depends(W.get_db)):
    """A small picture of one side of a design, for the designs list."""
    plan = get_plan(db, pid, "cards")
    d = get_design(db, pid, did)
    found = render.art_for(d, "back" if side == "back" else "front", plan["params"].get("shared_back"))
    if not found:
        raise HTTPError(404)
    path, index, _ = found
    return Response(page_png(_thumbs, path, index, 40, 200), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


def page_png(cache: dict, path: str, index: int, dpi: int, keep: int, max_px: int = 3000) -> bytes:
    """One artwork page as a PNG, kept in `cache` (at most `keep` of them). 404 if the page can't be read.
    At most `max_px` pixels on the long side, whatever the dpi: a poster-sized page at 150 dpi would be enormous."""
    key = (path, index, dpi)
    with W.ENGINE:
        if key not in cache:
            doc = None
            try:
                doc = render.open_art(path)
                page = doc[index]
                long_in = max(page.rect.width, page.rect.height) / 72
                cache[key] = page.get_pixmap(dpi=max(1, min(dpi, int(max_px / long_in)))).tobytes("png")
            except (ValueError, RuntimeError, OSError, IndexError):
                raise HTTPError(404) from None
            finally:
                if doc is not None:
                    doc.close()
            while len(cache) > keep:
                del cache[next(iter(cache))]
        return cache[key]


# ── pre-arranged sheets ───────────────────────────────────────────────────────
# A page that already holds several cards (the user arranged them, with cut lines or gaps) would otherwise be shrunk
# whole into every card slot. Such pages are spotted (sheets.detect) and shown for review; Split replaces the design
# with one per distinct card, cut from a new PDF kept like any upload, so nothing else needs to know.
BACK_LAYOUTS = {
    "long": "Turned over left to right (the usual double-sided setting)",
    "short": "Turned over top to bottom",
    "same": "In the same places as the fronts",
}


def sheet_of(path: str, sha: str, index: int):
    """The grid of cards on one page of a stored file, or None (remembered: the panel asks on every change)."""
    key = (sha, index)
    with W.ENGINE:
        if key not in _sheets:
            found = None
            try:
                doc = render.open_art(path)
                try:
                    if 0 <= index < doc.page_count:
                        found = sheets.detect(doc[index])
                finally:
                    doc.close()
            except Exception:      # an odd file must never break the panel: it just isn't offered for splitting
                log.exception("sheet detection failed for %s page %s", Path(path).name, index)
            _sheets[key] = found
            while len(_sheets) > KEEP_SHEETS:
                del _sheets[next(iter(_sheets))]
        return _sheets[key]


def back_sheet(d: dict, front_rect: pymupdf.Rect, doc_of) -> tuple[pymupdf.Document, int] | None:
    """The design's own back as a sheet of backs: (document, page) when it's a page about as big as the front sheet.
    A card-sized back is one back for every card instead (None here)."""
    if not d.get("back_path"):
        return None
    doc = doc_of(d["back_path"])
    i = d["back_index"] or 0
    if not 0 <= i < doc.page_count or doc[i].rect.get_area() < 0.5 * front_rect.get_area():
        return None
    return doc, i


def grid_from_form(page: pymupdf.Page, f: dict, detected):
    """The grid the review form describes, or the detected one when the form still says exactly that (so its own
    cut positions are kept, not evened out). Raises PlanError for a value that can't be."""
    w, h = page.rect.width / core.MM, page.rect.height / core.MM
    cols = layout.whole(f.get("cols"), "Cards across", 1, 20, 1)
    rows = layout.whole(f.get("rows"), "Cards down", 1, 20, 1)
    left = layout.number(f.get("left"), "Left edge", 0, w)
    top = layout.number(f.get("top"), "Top edge", 0, h)
    right = layout.number(f.get("right"), "Right edge", 0, w)
    bottom = layout.number(f.get("bottom"), "Bottom edge", 0, h)
    if right - left < 10 or bottom - top < 10:
        raise PlanError("The right edge must be right of the left one, and the bottom below the top.")
    if detected is not None and (cols, rows) == (detected.cols, detected.rows) and all(
            abs(a - b) <= 0.15 for a, b in zip((left, top, right, bottom), detected.edges_mm())):
        return detected
    return sheets.manual_grid(page, cols, rows, left, top, right, bottom)


def review_of(d: dict, form: dict | None) -> SimpleNamespace | None:
    """What the split review shows for one design: its grid (detected, guessed or as typed), the form's values and
    what splitting would make. None if its file can't be read."""
    detected = sheet_of(d["front_path"], d["front_sha"], d["front_index"])
    opened: dict[str, pymupdf.Document] = {}

    def doc_of(path):
        if path not in opened:
            opened[path] = render.open_art(path)
        return opened[path]

    with W.ENGINE:
        try:
            page = doc_of(d["front_path"])[d["front_index"]]
            problem = None
            if form:
                try:
                    g = grid_from_form(page, form, detected)
                except PlanError as e:
                    g, problem = detected or sheets.guess(page), str(e)
            else:
                g = detected or sheets.guess(page)
            backs = back_sheet(d, page.rect, doc_of) is not None
            size = (page.rect.width / core.MM, page.rect.height / core.MM)
        except (ValueError, RuntimeError, OSError, IndexError):
            return None
        finally:
            for doc in opened.values():
                doc.close()
    lay = (form or {}).get("layout") if (form or {}).get("layout") in sheets.LAYOUTS else "long"
    left, top, right, bottom = g.edges_mm()
    w, h = g.cell_mm
    q = f"cols={g.cols}&rows={g.rows}&left={left:.1f}&top={top:.1f}&right={right:.1f}&bottom={bottom:.1f}&layout={lay}"
    return SimpleNamespace(d=d, g=g, auto=detected is not None and g is detected, found=detected is not None,
                           cols=g.cols, rows=g.rows, left=round(left, 1), top=round(top, 1), right=round(right, 1),
                           bottom=round(bottom, 1), layout=lay, backs=backs, n=g.n, card=(round(w, 1), round(h, 1)),
                           page_mm=(round(size[0], 1), round(size[1], 1)), query=q, problem=problem)


def reviews(plan: dict, designs: list[dict], override: dict) -> list[SimpleNamespace]:
    """The designs to show a split review for: every one that looks like a sheet (unless the user said to keep it
    whole), and the one they asked to split by hand."""
    whole = set(plan["params"].get("whole") or [])
    asked = plan["params"].get("review")
    out = []
    for d in designs:
        if d["id"] != asked and (d["id"] in whole or sheet_of(d["front_path"], d["front_sha"], d["front_index"]) is None):
            continue
        r = review_of(d, override.get(d["id"]))
        if r:
            out.append(r)
    return out


def sheet_form(f) -> dict:
    return {k: f.get(k) for k in ("cols", "rows", "left", "top", "right", "bottom", "layout")}


def grid_fields(cols: str = Form(""), rows: str = Form(""), left: str = Form(""), top: str = Form(""),
                right: str = Form(""), bottom: str = Form(""), layout: str = Form("")) -> dict:
    """The split review's form, as a dependency."""
    return {"cols": cols, "rows": rows, "left": left, "top": top, "right": right, "bottom": bottom, "layout": layout}


@router.post("/cards/{pid}/designs/{did}/review", response_class=HTMLResponse)
def design_review(request: Request, pid: int, did: int, form: dict = Depends(grid_fields),
                  db: sqlite3.Connection = Depends(W.get_db)):
    """Open the split review for a design (Split… on a design the detector passed over), or show it again with the
    grid as just typed, to see the cuts move before splitting."""
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    set_extra(db, plan, "review", did)
    return panel(request, db, plan, override={did: form} if any(form[k] for k in form if k != "layout") else None)


@router.get("/cards/{pid}/designs/{did}/sheet.png")
def design_sheet_png(request: Request, pid: int, did: int, side: str = "front", db: sqlite3.Connection = Depends(W.get_db)):
    """A page of a design with the grid it would be split on drawn over it, each card numbered. On the back page the
    numbers say which front each back belongs to."""
    get_plan(db, pid, "cards")
    d = get_design(db, pid, did)
    side = sheet_for(side)
    r = review_of(d, sheet_form(request.query_params))
    if r is None:
        raise HTTPError(404)
    key = (d["front_sha"], d["front_index"], d["back_sha"], d["back_index"], r.g, r.layout, side)
    with W.ENGINE:
        if key not in _overlays:
            front = render.open_art(d["front_path"])
            try:
                page = front[d["front_index"]]
                if side == "front":
                    png = sheets.overlay_png(page, r.g)
                else:
                    other = render.open_art(d["back_path"]) if d.get("back_path") else None
                    try:
                        if other is None or not r.backs:
                            raise HTTPError(404)
                        back = other[d["back_index"] or 0]
                        bg = sheets.back_grid(r.g, back, r.layout)
                        order = [sheets.pair_cell(r.g, j, r.layout) for j in range(r.g.cols * r.g.rows)]
                        filled = tuple(sorted(sheets.pair_cell(r.g, i, r.layout) for i in (r.g.filled or range(r.g.cols * r.g.rows))))
                        png = sheets.overlay_png(back, sheets.SheetGrid(bg.xs, bg.ys, bg.source, filled), order=order)
                    finally:
                        if other is not None:
                            other.close()
            finally:
                front.close()
            _overlays[key] = png
            while len(_overlays) > KEEP:
                del _overlays[next(iter(_overlays))]
    return Response(_overlays[key], media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/cards/{pid}/designs/{did}/whole", response_class=HTMLResponse)
def design_whole(request: Request, pid: int, did: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Keep as one page: the design is what the user meant, however much it looks like a sheet."""
    plan = get_plan(db, pid, "cards")
    get_design(db, pid, did)
    whole = sorted(set(plan["params"].get("whole") or []) | {did})
    set_extra(db, plan, "whole", whole)
    if plan["params"].get("review") == did:
        set_extra(db, plan, "review", None)
    return panel(request, db, plans.get(db, pid))


@router.post("/cards/{pid}/designs/{did}/split", response_class=HTMLResponse)
def design_split(request: Request, pid: int, did: int, form: dict = Depends(grid_fields),
                 db: sqlite3.Connection = Depends(W.get_db)):
    """Replace a design that is a whole sheet of cards with one design per distinct card on it (fronts cut on the
    grid, backs paired and centred), and offer, or on a fresh plan use, the sheet's own card size and layout."""
    plan = get_plan(db, pid, "cards")
    d = get_design(db, pid, did)
    if why := locked(plan):
        return panel(request, db, plan, why, True)
    lay = form.get("layout") if form.get("layout") in sheets.LAYOUTS else "long"
    detected = sheet_of(d["front_path"], d["front_sha"], d["front_index"])
    stem = Path(d["front_name"] or d["name"]).stem or "card"
    opened: dict[str, pymupdf.Document] = {}

    def doc_of(path):
        if path not in opened:
            opened[path] = render.open_art(path)
        return opened[path]

    try:
        with W.ENGINE:
            try:
                src = doc_of(d["front_path"])
                page = src[d["front_index"]]
                g = grid_from_form(page, form, detected)
                if g.n < 2:
                    raise PlanError("That grid has fewer than two cards with artwork in them.")
                backs = back_sheet(d, page.rect, doc_of)
                data, cards = sheets.split(src, d["front_index"], g, backs[1] if backs else None, lay, stem,
                                           back_src=backs[0] if backs else None)
                suggestion, note = sheets.suggest_params(g, CardParams.from_dict(plan["params"]))
            finally:
                for doc in opened.values():
                    doc.close()
    except PlanError as e:
        return panel(request, db, plan, f"Not split: {e}", True, override={did: form})
    except (ValueError, RuntimeError, OSError, IndexError):
        return panel(request, db, plan, "Not split: the artwork file couldn't be read.", True)

    sha, path = store.save_file(f"{stem} cards.pdf", data)
    ref = {"sha": sha, "path": str(path), "name": f"{stem} cards.pdf"}
    common_back = None
    if d.get("back_path") and not backs:   # one card-sized back for the whole sheet: every card gets it
        common_back = {"sha": d["back_sha"], "path": d["back_path"], "index": d["back_index"] or 0, "name": d["back_name"]}
    others = [x for x in plans.designs(db, pid) if x["id"] != did]
    have = {(x["front_sha"], x["front_index"]) for x in others}
    room = MAX_DESIGNS - len(others)
    fresh = [c for c in cards if (sha, c.front) not in have]
    if not fresh:
        plans.remove_design(db, did)
        return panel(request, db, plans.get(db, pid), "Those cards are already in the plan, so the sheet was taken out.")
    left_out = max(0, len(fresh) - room)
    one = len(cards) == 1
    for c in fresh[:room]:
        back = {**ref, "index": c.back} if c.back is not None else common_back
        plans.add_design(db, pid, c.label, {**ref, "index": c.front}, back, copies=0 if one else c.count)
    plans.remove_design(db, did)
    plan = plans.get(db, pid)
    for k in ("review",):
        if plan["params"].get(k) == did:
            set_extra(db, plan, k, None)
    if did in (plan["params"].get("whole") or []):
        set_extra(db, plan, "whole", [x for x in plan["params"]["whole"] if x != did])

    total = sum(c.count for c in cards)
    what = (f"{total} identical cards, so one design" if one else
            f"{total} cards, {len(cards)} different designs" + (f" ({total - len(cards)} repeats merged)" if total > len(cards) else ""))
    msg = f"Split {d['name']} into {what}." + (" Backs paired and centred on their cards." if backs else "")
    if left_out:
        msg += f" {left_out} left out: a plan holds at most {MAX_DESIGNS} designs."
    current = CardParams.from_dict(plan["params"])
    if suggestion == current:
        return panel(request, db, plan, msg)
    if not others and not plan["progress"].get("front"):
        try:
            layout.grid(suggestion)
            save_params(db, plan, suggestion, drop=("sheet_suggest",))
            return go(request, f"/cards/{pid}?info={quote(msg + ' Card settings now match the sheet: ' + note + '.')}")
        except PlanError:
            pass
    set_extra(db, plan, "sheet_suggest", {"params": suggestion.to_dict(), "note": note})
    return panel(request, db, plan, msg)


@router.post("/cards/{pid}/params/from-sheet")
def cards_from_sheet(request: Request, pid: int, apply: str = Form("1"), db: sqlite3.Connection = Depends(W.get_db)):
    """Use (or decline) the card size and layout of the last sheet that was split."""
    plan = get_plan(db, pid, "cards")
    offer = plan["params"].get("sheet_suggest")
    if apply != "1" or not isinstance(offer, dict):
        set_extra(db, plan, "sheet_suggest", None)
        return panel(request, db, plan)
    if why := locked(plan):
        return panel(request, db, plan, f"Not changed: {why}", True)
    p = CardParams.from_dict(offer.get("params"))
    try:
        layout.grid(p)
    except PlanError as e:
        set_extra(db, plan, "sheet_suggest", None)
        return panel(request, db, plan, f"Not changed: {e}", True)
    save_params(db, plan, p, drop=("sheet_suggest",))
    return go(request, f"/cards/{pid}?info={quote('Card settings now match the sheet: ' + str(offer.get('note') or '') + '.')}")


# ── settings ──────────────────────────────────────────────────────────────────
@router.post("/cards/{pid}/params", response_class=HTMLResponse)
def cards_params(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db),
                 size: str = Form("uk"), card_w: str = Form(""), card_h: str = Form(""), gutter: str = Form(""),
                 margin: str = Form(""), cols: str = Form(""), rows: str = Form(""), count: str = Form(""),
                 flip: str = Form("long"), fit: str = Form("cover"), marks: str | None = Form(None)):
    plan = get_plan(db, pid, "cards")
    try:
        p = CardParams.from_form({"size": size, "card_w": card_w, "card_h": card_h, "gutter": gutter, "margin": margin,
                                  "cols": cols, "rows": rows, "count": count, "flip": flip, "fit": fit, "marks": marks})
        layout.grid(p)  # refuse a setting that can't be laid out now, with the reason, rather than saving it
    except PlanError as e:
        return panel(request, db, plan, f"Not saved: {e}", True)
    old = CardParams.from_dict(plan["params"])
    layout_changed = {k: v for k, v in p.to_dict().items() if k not in ("fit", "marks")} != {k: v for k, v in old.to_dict().items() if k not in ("fit", "marks")}
    if layout_changed and (why := locked(plan)):
        return panel(request, db, plan, f"Not saved: {why}", True)
    save_params(db, plan, p)
    return panel(request, db, plans.get(db, pid))


@router.post("/cards/{pid}/nudge", response_class=HTMLResponse)
def cards_nudge(request: Request, pid: int, back_dx: str = Form("0"), back_dy: str = Form("0"),
                db: sqlite3.Connection = Depends(W.get_db)):
    """Where the printer's feed puts the back page relative to the front, as measured with the registration test."""
    plan = get_plan(db, pid, "cards")
    try:
        cal = {"back_dx": layout.number(back_dx, "Across", -10, 10, 0.0), "back_dy": layout.number(back_dy, "Down", -10, 10, 0.0)}
    except PlanError as e:
        return panel(request, db, plan, f"Not saved: {e}", True)
    store.set_setting(db, "plan_cal", cal)
    return panel(request, db, plan, f"Back page will be moved {cal['back_dx']:g} mm across and {cal['back_dy']:g} mm down.")


# ── sheets ────────────────────────────────────────────────────────────────────
def sheet_for(request_side: str) -> str:
    if request_side not in ("front", "back"):
        raise HTTPError(404)
    return request_side


@router.get("/cards/{pid}/preview/{side}.png")
def cards_preview(pid: int, side: str, dpi: int = 60, v: str | None = None, db: sqlite3.Connection = Depends(W.get_db)):
    side = sheet_for(side)
    plan = get_plan(db, pid, "cards")
    st = card_state(db, plan)
    if not st.g or not st.designs:
        raise HTTPError(404)
    if v and v != st.token:
        return Response(status_code=409, headers={"Cache-Control": "no-store"})
    dpi = max(30, min(200, dpi))
    key = (st.token, side, dpi)
    with W.ENGINE:
        if key not in _previews:
            doc, _ = build_sheet(st, side)
            _previews[key] = render.preview_png(doc, st.g, st.p, side, st.nudge, dpi)
            doc.close()
            while len(_previews) > KEEP:
                del _previews[next(iter(_previews))]
    return Response(_previews[key], media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/cards/{pid}/sheet.pdf")
def cards_pdf(pid: int, side: str = "front", db: sqlite3.Connection = Depends(W.get_db)):
    side = sheet_for(side)
    st = card_state(db, get_plan(db, pid, "cards"))
    if not st.g or not st.designs:
        return Response("Nothing to show yet.", status_code=404)
    with W.ENGINE:
        doc, _ = build_sheet(st, side)
        pdf = doc.tobytes(garbage=3, deflate=True)
        doc.close()
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="rm-cards-{side}.pdf"'})


def sent(db, pid: int, side: str, dest, n_labels: int, cups_job):
    """Record a print that CUPS accepted. Returns the status chip, or None if that can't be read."""
    job_id = store.record_job(db, [], dest, 1, n_labels, 1, False, cups_job=cups_job, plan_id=pid, side=side, sheet_no=1)
    plans.bump_progress(db, pid, side)
    try:
        return W.job_context(db, store.get_job(db, job_id))
    except Exception:
        log.exception("couldn't read the status of CUPS job %s", cups_job)
        return None


class PrintRefused(Exception):
    """Why a plan sheet wasn't printed (or was, but couldn't be recorded), and the status to answer with.
    `sent` means CUPS has the sheet, so the plan may have changed: reply with a fresh copy of it."""

    def __init__(self, message: str, status: int = 200, sent: bool = False):
        super().__init__(message)
        self.message, self.status, self.sent = message, status, sent


def print_plan_sheet(db, plan: dict, side: str, prefix: str, build, n_labels: int) -> dict | None:
    """Draw, save, print and record one side of a plan: the part Cards and Freeform share. Call with PRINT_LOCK
    held, after the tab's own checks. `build()` returns (document, warnings) and is called with ENGINE held; the
    sheet is saved as {prefix}-{plan id}-{side}-{time}.pdf. CUPS is asked outside ENGINE. Returns the status chip
    (or None); raises PrintRefused with the message for the tab's reply."""
    with W.ENGINE:
        doc, warnings = build()
        if warnings:
            doc.close()
            raise PrintRefused("Nothing was printed: " + "; ".join(warnings))
        dest = CONFIG["out_dir"] / f"{prefix}-{plan['id']}-{side}-{dt.datetime.now():%Y%m%d-%H%M%S}.pdf"
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            render.save_plan_sheet(doc, dest)
        except OSError as e:
            raise PrintRefused(f"Couldn't save the sheet, so nothing was printed: {e}", 502) from None
        finally:
            doc.close()
    try:
        cups_job = core.print_sheet(dest, mono=False, profile="matte")
    except Exception as e:
        raise PrintRefused(f"Printing failed: {e}", 502) from None
    try:
        if side == "front" and stage(plan["progress"]) == "done":
            plans.reset_progress(db, plan["id"])  # a finished batch is behind us: this front starts a new one
        return sent(db, plan["id"], side, dest, n_labels, cups_job)
    except Exception as e:
        log.exception("sent to CUPS (job %s) but couldn't record it", cups_job)
        raise PrintRefused(f"It was sent to the printer, but I couldn't save that ({e}). "
                           "Check the printer before printing this side again.", 500, sent=True) from None


@router.post("/cards/{pid}/print", response_class=HTMLResponse)
def cards_print(request: Request, pid: int, side: str = Form("front"), v: str | None = Form(None),
                db: sqlite3.Connection = Depends(W.get_db)):
    side = sheet_for(side)
    plan = get_plan(db, pid, "cards")
    with W.PRINT_LOCK:
        st = card_state(db, plan)
        if v and v != st.token:
            return panel(request, db, plan, "This plan changed since you looked, so nothing was printed. Check it below, then print again.", True, 409)
        if not st.g or not st.designs:
            return panel(request, db, plan, st.problem or "Add some artwork first.", True)
        if side == "back" and not plan["progress"].get("front"):
            return panel(request, db, plan, "Print the front first, so you know which way round the sheet goes back in.", True)
        try:
            chip = print_plan_sheet(db, plan, side, "rm-cards", lambda: build_sheet(st, side), len(st.g.slots))
        except PrintRefused as e:
            return panel(request, db, plans.get(db, pid) if e.sent else plan, e.message, True, e.status)
    plan = plans.get(db, pid)
    msg = (f"Front sent to the printer. Now turn the sheet over, then press Print back." if side == "front"
           else "Back sent to the printer. Cut along the red lines and you're done.")
    reply = panel(request, db, plan, msg, chip=chip)
    reply.headers["HX-Trigger"] = "cards-printed"  # the page scrolls the "turn the sheet over" banner into view
    return reply


@router.post("/cards/{pid}/calibrate", response_class=HTMLResponse)
def cards_calibrate(request: Request, pid: int, side: str = Form("front"), db: sqlite3.Connection = Depends(W.get_db)):
    """Print the registration test (plain paper!). Not part of the plan's progress or its history."""
    side = sheet_for(side)
    plan = get_plan(db, pid, "cards")
    st = card_state(db, plan)
    if not st.g:
        return panel(request, db, plan, st.problem, True)
    dest = CONFIG["out_dir"] / f"rm-cards-registration-{side}.pdf"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with W.ENGINE:
            doc = render.registration_sheet(st.p, st.g, side, st.nudge)
            render.save_plan_sheet(doc, dest)
            doc.close()
        core.print_sheet(dest, mono=True, profile="plain")
    except Exception as e:
        return panel(request, db, plan, f"The test page didn't print: {e}", True, 502)
    return panel(request, db, plan, f"Sent the {side} registration test. Plain paper only"
                 + (": now turn it over as for a real card and press the Back test." if side == "front" else "."))


@router.post("/cards/{pid}/restart", response_class=HTMLResponse)
def cards_restart(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Forget what has been printed, so the front is the next job again (a new batch from the same layout)."""
    plan = get_plan(db, pid, "cards")
    plans.reset_progress(db, pid)
    return panel(request, db, plans.get(db, pid), "Starting again from the front.")
