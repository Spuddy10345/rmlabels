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
from types import SimpleNamespace

import pymupdf
from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as HTTPError

from . import core, layout, plans, render, store, web as W
from .config import CONFIG
from .inputs import ACCEPT, art_to_pdf, is_supported, open_source
from .layout import CardParams, PlanError

log = logging.getLogger("rmlabels.web")
router = APIRouter()
MAX_DESIGNS = 40          # per plan; a sheet only holds a few dozen cards anyway
MAX_PAGES = 40            # per uploaded file
_thumbs: dict[tuple, bytes] = {}      # (file, page, dpi) → PNG of the artwork, for the designs list
_previews: dict[tuple, bytes] = {}    # (plan token, side, dpi) → PNG of a sheet
KEEP = 24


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


def save_params(db, plan: dict, p: CardParams):
    plans.set_params(db, plan["id"], {**p.to_dict(), **({"shared_back": plan["params"]["shared_back"]} if plan["params"].get("shared_back") else {})})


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
          chip: dict | None = None):
    st = card_state(db, plan)
    n_cards = len(st.g.slots) if st.g else 0
    uncovered = sum(1 for i in st.assigned if not (st.designs[i]["back_path"] or st.shared_back))
    return W.templates.TemplateResponse(request, "_cards_panel.html", {
        "plan": plan, "st": st, "g": st.g, "p": st.p, "n_cards": n_cards, "counts": Counter(st.assigned), "cuts": layout.cut_lines(st.g) if st.g else [],
        "used_designs": len(set(st.assigned)), "no_back": uncovered, "stage": stage(plan["progress"]),
        "message": message, "error": error, "chip": chip, "version": st.token,
        "flip_text": FLIP_TEXT[st.p.flip],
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
    added, skipped = [], []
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
        except PlanError as e:
            skipped.append(str(e))
    msg = (f"Added {', '.join(added)}." if added else "Nothing new added.") + (" Skipped: " + "; ".join(skipped) if skipped else "")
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
