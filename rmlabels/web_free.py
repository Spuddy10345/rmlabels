"""Routes for the Freeform tab: artwork placed anywhere on an A4 sheet, front and back, saved as a layout.

The editor in the browser (freeform.js) owns the moving and resizing; it saves the whole layout as JSON after
each change, and this module checks it (layout.FreeLayout.from_dict), stores it in the plan's params, and draws
the sheets from it. Locking, tokens, calibration and the print flow are the Cards tab's (web_plan.py).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import logging
import os
import sqlite3
import threading
from urllib.parse import quote
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as HTTPError

from . import plans, render, web as W, web_plan as P
from .core import MM
from .inputs import ACCEPT
from .layout import MAX_LAYOUT_BYTES, FreeLayout, PlanError, free_warnings

log = logging.getLogger("rmlabels.web")
router = APIRouter()
_art: dict[tuple, bytes] = {}                       # (file, page, dpi) → PNG of a whole art page, for the editor
_sizes: dict[tuple, tuple[float, float]] = {}       # (file, page) → its size in mm, so the editor can place it at natural size
_previews: dict[tuple, bytes] = {}                  # (plan token, side, dpi) → PNG of a sheet
KEEP_ART = 60
MAX_NOTE = W.MAX_NOTE
LAYOUT_LOCK = threading.Lock()                      # read, compare and write a plan's layout in one go (two tabs saving)
STALE = "This layout was changed in another tab or on another device. Tap Reload to see it."
# for a page from before this check (no base sent): it has no Reload of ours, and a home-screen app no browser reload
OUT_OF_DATE = "This page is out of date, so this change wasn't saved. Tap Freeform at the top to load the current version."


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


def layout_rev(params: dict) -> str:
    """A short fingerprint of the stored layout alone. The editor sends it with each save (If-Match) so a tab that is
    behind can't overwrite newer work. It is not the print token: uploads, prints and calibration don't change it."""
    return hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:10]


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
    stage = P.stage(st.plan["progress"])
    return {"plan": st.plan, "token": st.token, "stage": stage, "n_front": n_front, "n_back": n_back,
            "flip_text": P.FLIP_TEXT[st.lay.flip], "front_printed": stage == "flip" and n_back > 0}


def back_to_do(plan: dict) -> bool:
    """For the list of other plans: the front is printed and there is a back still to print."""
    progress, items = plan["progress"], plan["params"].get("items") if isinstance(plan["params"], dict) else None
    has_back = isinstance(items, list) and any(isinstance(i, dict) and i.get("side") == "back" and i.get("design") is not None
                                               for i in items)
    return has_back and progress.get("front", 0) > progress.get("back", 0)


# ── pages ─────────────────────────────────────────────────────────────────────
def free_page(request: Request, db, plan: dict, note: str | None = None, info: str | None = None):
    plans.touch(db, plan["id"])  # reopening an older plan makes it the one the tab comes back to
    st = free_state(db, plan)
    with W.ENGINE:
        sizes = {d["id"]: art_size(d["front_path"], d["front_index"]) for d in st.designs}
    return W.templates.TemplateResponse(request, "freeform.html", {
        **status_context(st), "designs": st.designs, "sizes": sizes, "layout": st.lay.to_dict(), "rev": layout_rev(plan["params"]),
        "warnings": free_warnings(st.lay, st.names), "accept": ACCEPT,
        "recent": [{**r, "back_to_do": back_to_do(r)} for r in plans.recent(db, "free")],
        "chip": W.recent_job_chip(db), "templates": template_rows(db), "note": W.clean_note(note), "info": W.clean_note(info),
    })


@router.get("/free", response_class=HTMLResponse)
def free(request: Request, db: sqlite3.Connection = Depends(W.get_db)):
    return free_page(request, db, plans.current(db, "free", "Freeform", FreeLayout.default().to_dict()))


@router.get("/free/{pid}", response_class=HTMLResponse)
def free_open(request: Request, pid: int, note: str | None = None, info: str | None = None,
              db: sqlite3.Connection = Depends(W.get_db)):
    return free_page(request, db, get_plan(db, pid), note, info)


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
def designs_in(name: str, doc) -> list[tuple[str, int, None]]:
    """(display name, page, None) for each design in a file: every page is one (Freeform has no front/back pairs:
    an item says its side). The same shape as render.designs_in, which is the Cards tab's way of splitting a file."""
    stem, pages = Path(name).stem, doc.page_count
    return [(stem if pages == 1 else f"{stem} p{i + 1}", i, None) for i in range(pages)]


@router.post("/free/{pid}/upload", response_class=HTMLResponse)
def free_upload(request: Request, pid: int, files: list[UploadFile] = [], db: sqlite3.Connection = Depends(W.get_db)):
    """Every page of every file becomes one design."""
    plan = get_plan(db, pid)
    files = [f for f in files if f.filename]
    if not files:
        return designs_list(request, db, free_state(db, plan), "Choose a file first.", True)
    added, skipped = [], []
    for f in files:
        try:
            with W.ENGINE:
                name, data, doc = P.read_art(f)
                found = designs_in(name, doc)
                doc.close()
            ref = P.art_ref(name, data, 0)
            for label, index, _ in found:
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
    with LAYOUT_LOCK:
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
    reply.headers["HX-Trigger"] = json.dumps({"free-layout": {
        "layout": st.lay.to_dict(), "token": st.token, "rev": layout_rev(st.plan["params"])}})
    return reply


@router.get("/free/{pid}/art/{did}.png")
def free_art(pid: int, did: int, dpi: int = 100, db: sqlite3.Connection = Depends(W.get_db)):
    """The whole art page (the editor does the cropping), for placing on the editor's sheet."""
    get_plan(db, pid)
    d = P.get_design(db, pid, did)
    png = P.page_png(_art, d["front_path"], d["front_index"], max(30, min(150, dpi)), KEEP_ART)
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


# ── templates ─────────────────────────────────────────────────────────────────
def read_templates(db, tid: int | None = None) -> list[dict]:
    """Freeform template rows, newest first. A payload that isn't a JSON object comes back as None (plans.templates would
    raise on it), so one damaged row can be listed, refused and deleted rather than breaking the tab."""
    sql, args = "SELECT * FROM templates WHERE mode = 'free'", ()
    if tid is not None:
        sql, args = sql + " AND id = ?", (tid,)
    out = []
    for r in db.execute(sql + " ORDER BY id DESC", args):
        try:
            payload = json.loads(r["payload"])
        except (ValueError, RecursionError):
            payload = None
        out.append({**dict(r), "payload": payload if isinstance(payload, dict) else None})
    return out


def template_rows(db) -> list[dict]:
    """The Freeform templates with a one-line description of each, for the list."""
    rows = []
    for t in read_templates(db):
        try:
            items = t["payload"]["layout"]["items"]
            n_art = len(t["payload"].get("art", {})) if t["kind"] == "full" else 0
            summary = (f"{len(items)} box(es), {n_art} pieces of artwork" if t["kind"] == "full"
                       else f"{len(items)} empty boxes")
        except (KeyError, TypeError, AttributeError):
            summary = None
        rows.append({**t, "summary": summary or "can't be read", "readable": summary is not None})
    return rows


def templates_list(request: Request, db, plan: dict, message: str | None = None, error: bool = False):
    return W.templates.TemplateResponse(request, "_free_templates.html", {
        "plan": plan, "templates": template_rows(db), "oob": True, "message": message, "error": error})


def get_template(db, tid: int) -> dict:
    found = read_templates(db, tid)
    if not found:
        raise HTTPError(404)
    return found[0]


@router.post("/free/{pid}/templates", response_class=HTMLResponse)
def free_template_save(request: Request, pid: int, name: str = Form(""), kind: str = Form(""),
                       db: sqlite3.Connection = Depends(W.get_db)):
    """Keep this plan's layout for reuse: "full" with its artwork, or "positions" with every box emptied."""
    plan = get_plan(db, pid)
    if kind not in ("full", "positions"):
        raise HTTPError(422, "Choose whether to save it with the artwork or as empty boxes (full or positions).")
    by_id = {d["id"]: d for d in plans.designs(db, pid)}
    try:
        layout = FreeLayout.from_dict(plan["params"], set(by_id)).to_dict()
    except PlanError as e:
        raise HTTPError(422, f"This layout can't be saved yet: {e}") from None
    if kind == "positions":
        payload = {"layout": {**layout, "items": [{**i, "design": None} for i in layout["items"]]}}
    else:
        used = {i["design"] for i in layout["items"] if i["design"] is not None}
        payload = {"layout": layout, "art": {
            str(did): {"sha": d["front_sha"], "path": d["front_path"], "index": d["front_index"], "name": d["front_name"]}
            for did, d in by_id.items() if did in used}}
    plans.save_template(db, name, "free", kind, payload)
    return templates_list(request, db, plan, "Saved the template." if kind == "full" else "Saved the template as empty boxes.")


@router.post("/free/templates/{tid}/apply")
def free_template_apply(request: Request, tid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Start a new plan from a template (the current plan is never touched). Artwork whose file has gone from the disk
    leaves its boxes empty, and the new page says so once, in ?note=."""
    t = get_template(db, tid)
    payload = t["payload"]
    try:
        raw = payload["layout"]
        FreeLayout.from_dict(raw)
        art = payload.get("art") if t["kind"] == "full" else {}
        art = art if isinstance(art, dict) else {}
    except (KeyError, TypeError, AttributeError, PlanError):
        raise HTTPError(422, "That template can't be read.") from None
    pid = plans.create(db, "free", t["name"], FreeLayout.default().to_dict())
    remap: dict[int, int] = {}      # the template's design id → the new plan's
    lost: dict[int, str] = {}       # ids whose file is gone → its name
    for item in raw["items"]:
        old = item["design"]
        if old is None or old in remap or old in lost:
            continue
        ref = art.get(str(old))
        found = P.stored_designs({k: ref[k] for k in ("sha", "path", "name")}, designs_in) if usable_art(ref) else None
        page = next((d for d in found or () if d[1]["index"] == ref["index"]), None)   # named as its upload named it
        if page:
            remap[old] = plans.add_design(db, pid, page[0], page[1])
        else:
            lost[old] = ref["name"] if isinstance(ref, dict) and isinstance(ref.get("name"), str) else "unknown file"
    items = [{**i, "design": remap.get(i["design"])} for i in raw["items"]]
    emptied = sum(1 for i in raw["items"] if i["design"] in lost)
    plans.set_params(db, pid, FreeLayout.from_dict({**raw, "items": items}, set(remap.values())).to_dict())
    url = f"/free/{pid}"
    if emptied and t["kind"] == "full":
        note = f"{emptied} empty box(es): artwork file missing ({', '.join(dict.fromkeys(lost.values()))})."
        url += "?note=" + quote(note[:MAX_NOTE], safe="")
    return P.go(request, url)


def usable_art(ref) -> bool:
    """A template's art entry that is well formed and whose file is still on the disk."""
    return (isinstance(ref, dict) and isinstance(ref.get("path"), str) and isinstance(ref.get("sha"), str)
            and isinstance(ref.get("name"), str) and isinstance(ref.get("index"), int) and not isinstance(ref["index"], bool)
            and ref["index"] >= 0 and os.path.exists(ref["path"]))


@router.post("/free/templates/{tid}/delete", response_class=HTMLResponse)
def free_template_delete(request: Request, tid: int, pid: int = Form(...), db: sqlite3.Connection = Depends(W.get_db)):
    """pid is the plan whose page the list is on, so the fragment's Save form stays pointed at it."""
    plan = get_plan(db, pid)
    get_template(db, tid)
    plans.delete_template(db, tid)
    return templates_list(request, db, plan, "Deleted the template.")


# ── the layout ────────────────────────────────────────────────────────────────
@router.post("/free/{pid}/layout")
async def free_layout(request: Request, pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """Store the editor's layout. Answers JSON either way: {"token", "rev", "warnings"}, or {"error"} with a 4xx.

    The If-Match header is the revision (layout_rev) the editor's layout is based on. A save based on anything but
    the stored layout is refused with 409 {"stale": true}: another tab or device has saved since, and storing this
    one would silently throw that work away. A save with no base at all is refused too (428): every editor sends one,
    so a request without it comes from a page older than this check, which can't know what it would overwrite."""
    body = bytearray()
    async for chunk in request.stream():   # stop reading at the limit rather than taking in the whole upload allowance
        body += chunk
        if len(body) > MAX_LAYOUT_BYTES:
            return JSONResponse({"error": "That layout is too big."}, status_code=413)
    base = request.headers.get("if-match", "").strip().strip('"')
    return await run_in_threadpool(save_layout, db, pid, bytes(body), base)


def save_layout(db, pid: int, body: bytes, base: str = "") -> JSONResponse:
    with LAYOUT_LOCK:
        plan = plans.get(db, pid)
        if not plan or plan["mode"] != "free" or plan["archived"]:
            return JSONResponse({"error": "This plan isn't there any more."}, status_code=404)
        if not base:
            return JSONResponse({"error": OUT_OF_DATE, "stale": True}, status_code=428)
        if base != layout_rev(plan["params"]):
            return JSONResponse({"error": STALE, "stale": True}, status_code=409)
        return check_and_store(db, pid, body)


def check_and_store(db, pid: int, body: bytes) -> JSONResponse:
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
    return JSONResponse({"token": plans.token(plan, designs, extra=P.calibration(db)), "rev": layout_rev(plan["params"]),
                         "warnings": free_warnings(lay, {d["id"]: d["name"] for d in designs})})


@router.get("/free/{pid}/layout.json")
def free_layout_now(pid: int, db: sqlite3.Connection = Depends(W.get_db)):
    """The stored layout, its revision and the print token: an editor coming back to the screen checks it is current."""
    st = free_state(db, get_plan(db, pid))
    return JSONResponse({"rev": layout_rev(st.plan["params"]), "token": st.token, "layout": st.plan["params"]},
                        headers={"Cache-Control": "no-store"})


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
        try:
            chip = P.print_plan_sheet(db, plan, side, "rm-free", lambda: render.free_sheet(st.lay, st.by_id, side, st.nudge), n_items)
        except P.PrintRefused as e:
            return status(request, db, plans.get(db, pid) if e.sent else plan, e.message, True, e.status)
    if side == "back":
        msg = "Back sent to the printer."
    elif printable(st.lay, "back"):
        msg = f"Front sent to the printer. Now turn the sheet over, then press Print back. {P.FLIP_TEXT[st.lay.flip]}"
    else:
        msg = "Front sent to the printer."
    return status(request, db, plans.get(db, pid), msg, chip=chip)
