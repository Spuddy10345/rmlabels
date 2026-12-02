"""Routes for the Freeform tab: artwork placed anywhere on an A4 sheet, front and back, saved as a layout.

The editor in the browser (freeform.js) owns the moving and resizing; it saves the whole layout as JSON after
each change, and this module checks it (layout.FreeLayout.from_dict), stores it in the plan's params, and draws
the sheets from it. Locking, tokens, calibration and the print flow are the Cards tab's (web_plan.py).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as HTTPError

from . import core, plans, render, store, web as W, web_plan as P
from .config import CONFIG
from .core import MM
from .inputs import ACCEPT
from .layout import MAX_LAYOUT_BYTES, FreeLayout, PlanError, free_warnings

log = logging.getLogger("rmlabels.web")
router = APIRouter()
_art: dict[tuple, bytes] = {}                       # (file, page, dpi) → PNG of a whole art page, for the editor
_sizes: dict[tuple, tuple[float, float]] = {}       # (file, page) → its size in mm, so the editor can place it at natural size
_previews: dict[tuple, bytes] = {}                  # (plan token, side, dpi) → PNG of a sheet
KEEP_ART = 60


# ── state ─────────────────────────────────────────────────────────────────────
def get_plan(db, pid: int) -> dict:
    return P.get_plan(db, pid, "free")


def free_state(db, plan: dict) -> SimpleNamespace:
    """Everything the page and the sheets are built from, worked out once."""
    designs = plans.designs(db, plan["id"])
    cal = P.calibration(db)
    try:
        lay = FreeLayout.from_dict(plan["params"])   # checked when it was saved; this only guards against a hand-edited database
    except PlanError as e:
        log.warning("Freeform plan %s has an unreadable layout (%s); showing an empty one", plan["id"], e)
        lay = FreeLayout.default()
    return SimpleNamespace(plan=plan, lay=lay, designs=designs, by_id={d["id"]: d for d in designs},
                           names={d["id"]: d["name"] for d in designs}, cal=cal, nudge=(cal["back_dx"], cal["back_dy"]),
                           token=plans.token(plan, designs, extra=cal))


def printable(lay: FreeLayout, side: str) -> int:
    """How many items on that side would print (empty placeholder boxes never do)."""
    return sum(1 for i in lay.items if i.side == side and i.design is not None)


def art_size(path: str, index: int) -> tuple[float, float] | None:
    """(width, height) in mm of one art page, or None if it can't be read. Call with ENGINE held."""
    key = (path, index)
    if key not in _sizes:
        try:
            doc = render.open_art(path)
            rect = doc[index].rect
            doc.close()
        except (ValueError, RuntimeError, OSError, IndexError):
            return None
        _sizes[key] = (round(rect.width / MM, 2), round(rect.height / MM, 2))
        while len(_sizes) > 1000:
            del _sizes[next(iter(_sizes))]
    return _sizes[key]


def designs_list(request: Request, db, st: SimpleNamespace, message: str | None = None, error: bool = False):
    with W.ENGINE:
        sizes = {d["id"]: art_size(d["front_path"], d["front_index"]) for d in st.designs}
    return W.templates.TemplateResponse(request, "_free_designs.html", {
        "plan": st.plan, "designs": st.designs, "sizes": sizes, "token": st.token, "oob": True,
        "message": message, "error": error})


def status(request: Request, db, plan: dict, message: str | None = None, error: bool = False, code: int = 200,
           chip: dict | None = None):
    """The print card: where the plan is (front, turn over, done), the PDFs and the Print buttons. It also updates the
    page's token (#free-v), except after a stale-token refusal: the editor may be showing something other than what is
    stored, and handing it the stored layout's token would let the next tap print that instead."""
    return W.templates.TemplateResponse(request, "_free_status.html", {
        **status_context(free_state(db, plan)), "oob": True, "send_token": code != 409, "message": message, "error": error,
        "chip": chip,
    }, status_code=code)


def status_context(st: SimpleNamespace) -> dict:
    n_front, n_back = printable(st.lay, "front"), printable(st.lay, "back")
    return {"plan": st.plan, "token": st.token, "stage": P.stage(st.plan["progress"]), "n_front": n_front, "n_back": n_back,
            "flip_text": P.FLIP_TEXT[st.lay.flip]}


# ── pages ─────────────────────────────────────────────────────────────────────
def free_page(request: Request, db, plan: dict):
    plans.touch(db, plan["id"])  # reopening an older plan makes it the one the tab comes back to
    st = free_state(db, plan)
    with W.ENGINE:
        sizes = {d["id"]: art_size(d["front_path"], d["front_index"]) for d in st.designs}
    return W.templates.TemplateResponse(request, "freeform.html", {
        **status_context(st), "designs": st.designs, "sizes": sizes, "layout": st.lay.to_dict(),
        "warnings": free_warnings(st.lay, st.names), "accept": ACCEPT, "recent": plans.recent(db, "free"),
        "chip": W.recent_job_chip(db),
    })


@router.get("/free", response_class=HTMLResponse)
def free(request: Request, db: sqlite3.Connection = Depends(W.get_db)):
    return free_page(request, db, plans.current(db, "free", "Freeform", FreeLayout.default().to_dict()))


@router.get("/free/{pid}", response_class=HTMLResponse)
def free_open(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    return free_page(request, db, get_plan(db, pid))


@router.post("/free/new")
def free_new(request: Request, db: sqlite3.Connection = Depends(W.get_db)):
    pid = plans.create(db, "free", f"Freeform {dt.datetime.now():%d %b %H:%M}", FreeLayout.default().to_dict())
    return P.go(request, f"/free/{pid}")


@router.post("/free/{pid}/rename")
def free_rename(pid: int, name: str = Form(""), db: sqlite3.Connection = Depends(W.get_db)):
    get_plan(db, pid)
    plans.rename(db, pid, name)
    return Response(status_code=204)


@router.post("/free/{pid}/archive")
def free_archive(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Put the plan away (its artwork and prints stay) and start from a fresh one."""
    get_plan(db, pid)
    plans.archive(db, pid)
    return P.go(request, "/free")


# ── artwork ───────────────────────────────────────────────────────────────────
@router.post("/free/{pid}/upload", response_class=HTMLResponse)
def free_upload(request: Request, pid: int, files: list[UploadFile] = [], db: sqlite3.Connection = Depends(W.get_db)):
    """Every page of every file becomes one design (Freeform has no front/back pairs: an item says its side)."""
    plan = get_plan(db, pid)
    files = [f for f in files if f.filename]
    if not files:
        return designs_list(request, db, free_state(db, plan), "Choose a file first.", True)
    added, skipped = [], []
    for f in files:
        try:
            with W.ENGINE:
                name, data, doc = P.read_art(f)
                pages = doc.page_count
                doc.close()
            ref = P.art_ref(name, data, 0)
            stem = Path(name).stem
            for index in range(pages):
                label = stem if pages == 1 else f"{stem} p{index + 1}"
                have = {(d["front_sha"], d["front_index"]) for d in plans.designs(db, pid)}
                if (ref["sha"], index) in have:
                    skipped.append(f"{label} (already added)")
                    continue
                if len(have) >= P.MAX_DESIGNS:
                    raise PlanError(f"A plan holds at most {P.MAX_DESIGNS} pieces of artwork.")
                plans.add_design(db, pid, label, {**ref, "index": index})
                added.append(label)
        except PlanError as e:
            skipped.append(str(e))
    msg = (f"Added {', '.join(added)}." if added else "Nothing new added.") + (" Skipped: " + "; ".join(skipped) if skipped else "")
    return designs_list(request, db, free_state(db, plans.get(db, pid)), msg, error=bool(skipped) and not added)


@router.post("/free/{pid}/designs/{did}/remove", response_class=HTMLResponse)
def free_design_remove(request: Request, pid: int, did: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Take a piece of artwork out of the plan. The boxes it filled stay where they were, as empty placeholders,
    and the editor is sent the new layout (it can't know otherwise) in the free-layout event."""
    plan = get_plan(db, pid)
    P.get_design(db, pid, did)
    lay = free_state(db, plan).lay
    emptied = sum(1 for i in lay.items if i.design == did)
    lay = dataclasses.replace(lay, items=tuple(dataclasses.replace(i, design=None) if i.design == did else i for i in lay.items))
    plans.set_params(db, pid, lay.to_dict())
    plans.remove_design(db, did)
    st = free_state(db, plans.get(db, pid))
    msg = f"Removed. {emptied} box(es) it filled are now empty." if emptied else "Removed."
    reply = designs_list(request, db, st, msg)
    reply.headers["HX-Trigger"] = json.dumps({"free-layout": {"layout": st.lay.to_dict(), "token": st.token}})
    return reply


@router.get("/free/{pid}/art/{did}.png")
def free_art(pid: int, did: int, dpi: int = 100, db: sqlite3.Connection = Depends(W.get_db)):
    """The whole art page (the editor does the cropping), for placing on the editor's sheet."""
    get_plan(db, pid)
    d = P.get_design(db, pid, did)
    dpi = max(30, min(150, dpi))
    key = (d["front_path"], d["front_index"], dpi)
    with W.ENGINE:
        if key not in _art:
            try:
                doc = render.open_art(d["front_path"])
                _art[key] = doc[d["front_index"]].get_pixmap(dpi=dpi).tobytes("png")
                doc.close()
            except (ValueError, RuntimeError, OSError, IndexError):
                raise HTTPError(404) from None
            while len(_art) > KEEP_ART:
                del _art[next(iter(_art))]
    return Response(_art[key], media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


# ── the layout ────────────────────────────────────────────────────────────────
@router.post("/free/{pid}/layout")
async def free_layout(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Store the editor's layout. Answers JSON either way: {"token", "warnings"}, or {"error"} with a 4xx."""
    body = bytearray()
    async for chunk in request.stream():   # stop reading at the limit rather than taking in the whole upload allowance
        body += chunk
        if len(body) > MAX_LAYOUT_BYTES:
            return JSONResponse({"error": "That layout is too big."}, status_code=413)
    return await run_in_threadpool(save_layout, db, pid, bytes(body))


def save_layout(db, pid: int, body: bytes) -> JSONResponse:
    plan = plans.get(db, pid)
    if not plan or plan["mode"] != "free" or plan["archived"]:
        return JSONResponse({"error": "This plan isn't there any more."}, status_code=404)
    try:
        raw = json.loads(body)
    except (ValueError, RecursionError):   # ValueError covers bad JSON, bad UTF-8 and over-long integers
        return JSONResponse({"error": "That layout isn't valid JSON."}, status_code=422)
    designs = plans.designs(db, pid)
    try:
        lay = FreeLayout.from_dict(raw, {d["id"] for d in designs})
    except PlanError as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    plans.set_params(db, pid, lay.to_dict())
    plan = plans.get(db, pid)
    return JSONResponse({"token": plans.token(plan, designs, extra=P.calibration(db)),
                         "warnings": free_warnings(lay, {d["id"]: d["name"] for d in designs})})


# ── sheets ────────────────────────────────────────────────────────────────────
@router.get("/free/{pid}/preview/{side}.png")
def free_preview(pid: int, side: str, dpi: int = 60, v: str | None = None, db: sqlite3.Connection = Depends(W.get_db)):
    side = P.sheet_for(side)
    st = free_state(db, get_plan(db, pid))
    if v and v != st.token:
        return Response(status_code=409, headers={"Cache-Control": "no-store"})
    if not printable(st.lay, side):
        raise HTTPError(404)
    dpi = max(30, min(200, dpi))
    key = (st.token, side, dpi)
    with W.ENGINE:
        if key not in _previews:
            doc, _ = render.free_sheet(st.lay, st.by_id, side, st.nudge)
            _previews[key] = render.free_preview_png(doc, st.lay, side, dpi)
            doc.close()
            while len(_previews) > P.KEEP:
                del _previews[next(iter(_previews))]
    return Response(_previews[key], media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/free/{pid}/sheet.pdf")
def free_pdf(pid: int, side: str = "front", db: sqlite3.Connection = Depends(W.get_db)):
    side = P.sheet_for(side)
    st = free_state(db, get_plan(db, pid))
    if not printable(st.lay, side):
        return Response(f"Nothing on the {side} yet.", status_code=404)
    with W.ENGINE:
        doc, _ = render.free_sheet(st.lay, st.by_id, side, st.nudge)
        pdf = doc.tobytes(garbage=3, deflate=True)
        doc.close()
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="rm-free-{side}.pdf"'})


def sent(db, pid: int, side: str, dest, n_items: int, cups_job):
    """Record a print that CUPS accepted. Returns the status chip, or None if that can't be read."""
    job_id = store.record_job(db, [], dest, 1, n_items, 1, False, cups_job=cups_job, plan_id=pid, side=side, sheet_no=1)
    plans.bump_progress(db, pid, side)
    try:
        return W.job_context(db, store.get_job(db, job_id))
    except Exception:
        log.exception("couldn't read the status of CUPS job %s", cups_job)
        return None


@router.post("/free/{pid}/print", response_class=HTMLResponse)
def free_print(request: Request, pid: int, side: str = Form("front"), v: str | None = Form(None),
               db: sqlite3.Connection = Depends(W.get_db)):
    side = P.sheet_for(side)
    with W.PRINT_LOCK:
        plan = get_plan(db, pid)    # read under the lock: the token must describe exactly what gets printed
        st = free_state(db, plan)
        if v and v != st.token:
            return status(request, db, plan, "This layout changed since you looked, so nothing was printed. "
                          "Reload the page to see the saved layout, then print again.", True, 409)
        n_items = printable(st.lay, side)
        if not n_items:
            return status(request, db, plan, f"Nothing to print on the {side}: put some artwork on it first.", True)
        if side == "back" and printable(st.lay, "front") and not plan["progress"].get("front"):
            return status(request, db, plan, "Print the front first, so you know which way round the sheet goes back in.", True)
        with W.ENGINE:
            doc, warnings = render.free_sheet(st.lay, st.by_id, side, st.nudge)
            if warnings:
                doc.close()
                return status(request, db, plan, "Nothing was printed: " + "; ".join(warnings), True)
            dest = CONFIG["out_dir"] / f"rm-free-{pid}-{side}-{dt.datetime.now():%Y%m%d-%H%M%S}.pdf"
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                render.save_plan_sheet(doc, dest)
            except OSError as e:
                return status(request, db, plan, f"Couldn't save the sheet, so nothing was printed: {e}", True, 502)
            finally:
                doc.close()
        try:
            cups_job = core.print_sheet(dest, mono=False, profile="matte")
        except Exception as e:
            return status(request, db, plan, f"Printing failed: {e}", True, 502)
        try:
            if side == "front" and P.stage(plan["progress"]) == "done":
                plans.reset_progress(db, pid)  # a finished batch is behind us: this front starts a new one
            chip = sent(db, pid, side, dest, n_items, cups_job)
        except Exception as e:
            log.exception("sent to CUPS (job %s) but couldn't record it", cups_job)
            return status(request, db, plans.get(db, pid), f"It was sent to the printer, but I couldn't save that ({e}). "
                          "Check the printer before printing this side again.", True, 500)
    if side == "back":
        msg = "Back sent to the printer."
    elif printable(st.lay, "back"):
        msg = f"Front sent to the printer. Now turn the sheet over, then press Print back. {P.FLIP_TEXT[st.lay.flip]}"
    else:
        msg = "Front sent to the printer."
    return status(request, db, plans.get(db, pid), msg, chip=chip)
