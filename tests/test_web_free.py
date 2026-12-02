import json
import re

import pymupdf
import pytest
from fastapi.testclient import TestClient

from rmlabels import core, plans, store, web, web_free
from rmlabels.core import MM
from rmlabels.layout import FreeLayout


def art_pdf(pages=1, w=60, h=40) -> bytes:
    """A PDF with `pages` solid-colour pages of w × h mm."""
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page(width=w * MM, height=h * MM)
        page.draw_rect(page.rect, color=None, fill=((n * 0.3) % 1, 0.4, 0.8))
    return doc.tobytes()


@pytest.fixture
def client(monkeypatch):
    with store.session() as db:
        for table in ("plans", "plan_designs", "templates", "jobs"):
            db.execute(f"DELETE FROM {table}")
        db.commit()
    printed = []
    monkeypatch.setattr(core, "print_sheet", lambda dest, **kw: printed.append((dest, kw)) or 654)
    monkeypatch.setattr(core, "job_status", lambda job_id: ("printing", ""))
    c = TestClient(web.app)
    c.printed = printed
    return c


def open_plan(client) -> int:
    return int(re.search(r"/free/(\d+)/upload", client.get("/free").text).group(1))


def upload(client, pid, name="logo.pdf", data=None):
    return client.post(f"/free/{pid}/upload", files=[("files", (name, data or art_pdf(), "application/pdf"))])


def with_art(client, pages=1) -> tuple[int, list[int]]:
    pid = open_plan(client)
    upload(client, pid, data=art_pdf(pages))
    return pid, [d["id"] for d in plans.designs(store.connect(), pid)]


def item(did, side="front", n=1, **kw) -> dict:
    return {"id": f"i{n}", "design": did, "side": side, "x": 20, "y": 20 + n, "w": 60, "h": 40, "rot": 0,
            "crop": {"l": 0, "t": 0, "r": 0, "b": 0}, "border": {"w": 0, "color": "#000000"}, "z": n, **kw}


def lay(*items) -> dict:
    return {**FreeLayout.default().to_dict(), "items": list(items)}


def rev_of(pid) -> str | None:
    """The stored layout's revision: what an editor that is up to date sends with its next save."""
    plan = plans.get(store.connect(), pid)
    return web_free.layout_rev(plan["params"]) if plan else None


def post_layout(client, pid, body, base=..., **headers):
    """Save a layout as the editor does, based on the stored one unless `base` says otherwise (None: no base at all)."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    base = rev_of(pid) if base is ... else base
    if base is not None:
        headers["if-match"] = base
    return client.post(f"/free/{pid}/layout", content=raw, headers={"content-type": "application/json", **headers})


def page_rev(client, pid) -> str:
    return re.search(r'id="ff-editor"[^>]*data-rev="(\w+)"', client.get(f"/free/{pid}").text).group(1)


def v_of(client, pid) -> str:
    return re.search(r'id="free-v" name="v" value="(\w+)"', client.get(f"/free/{pid}").text).group(1)


def params(pid) -> dict:
    return plans.get(store.connect(), pid)["params"]


def test_tab_opens_on_a_saved_plan(client):
    r = client.get("/free")
    assert r.status_code == 200 and 'aria-current="page">Freeform' in r.text
    assert r.text.count('id="free-v"') == 1 and r.text.count('id="toast"') == 1 and r.text.count('id="job"') == 1
    pid = int(re.search(r'hx-post="/free/(\d+)/upload"', r.text).group(1))
    assert params(pid) == FreeLayout.default().to_dict()
    assert open_plan(client) == pid                                   # the tab comes back to the same plan
    assert 'aria-current="page">Freeform' not in client.get("/cards").text
    assert client.get("/free/99999").status_code == 404


def test_upload_makes_one_design_per_page(client):
    pid = open_plan(client)
    data = art_pdf(3)
    r = upload(client, pid, "sheet.pdf", data)
    assert r.status_code == 200 and "sheet p1" in r.text and "sheet p3" in r.text
    ds = plans.designs(store.connect(), pid)
    assert [d["front_index"] for d in ds] == [0, 1, 2] and all(d["back_path"] is None for d in ds)
    assert re.search(rf'data-design="{ds[0]["id"]}"[^>]*data-w="60(\.0+)?"[^>]*data-h="40(\.0+)?"', r.text)
    r = upload(client, pid, "sheet.pdf", data)
    assert "already added" in r.text and len(plans.designs(store.connect(), pid)) == 3
    assert 'id="free-v"' in r.text                                    # the token moves with the artwork
    assert 'data-arm="Tap again to remove; its boxes stay, empty"' in r.text     # says what removing does to the sheet

    png = client.get(f"/free/{pid}/art/{ds[0]['id']}.png", params={"dpi": 30})
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    assert pymupdf.Pixmap(png.content).width == round(60 / 25.4 * 30)     # the whole page, uncropped
    assert client.get(f"/free/{pid}/art/{ds[0]['id']}.png", params={"dpi": 9999}).status_code == 200
    other = int(re.search(r"/free/(\d+)", client.post("/free/new", follow_redirects=False).headers["location"]).group(1))
    assert client.get(f"/free/{other}/art/{ds[0]['id']}.png").status_code == 404    # not that plan's artwork

    assert "a PDF or image" in upload(client, pid, "notes.txt", b"hi").text
    assert "Choose a file first" in client.post(f"/free/{pid}/upload").text


def test_layout_round_trips_and_returns_a_token(client):
    pid, (did,) = with_art(client)
    sent = lay(item(did, rot=30, crop={"l": 0.2, "t": 0, "r": 0, "b": 0}), item(None, n=2), item(did, "back", 3, x=1))
    r = post_layout(client, pid, sent)
    assert r.status_code == 200
    body = r.json()
    assert body["token"] == v_of(client, pid)
    assert "1 empty box(es) won't print." in body["warnings"] and any("cut off" in w for w in body["warnings"])
    assert params(pid) == FreeLayout.from_dict(sent).to_dict()
    page = client.get(f"/free/{pid}").text
    assert json.loads(re.search(r'<script type="application/json" id="free-layout">(.*?)</script>', page, re.S).group(1)) == params(pid)


def test_layout_rejects_bad_input(client):
    pid, (did,) = with_art(client)
    assert post_layout(client, pid, lay(item(did))).status_code == 200
    before = params(pid)
    nan = lay(item(did))
    nan["items"][0]["x"] = float("nan")
    bad = {
        "foreign design": lay(item(did + 999)),
        "NaN": json.dumps(nan).encode(),
        "201 items": lay(*(item(did, n=n) for n in range(201))),
        "not JSON": b"{nope",
        "not an object": [],
        "not UTF-8": b'{"v": 1, "\xff": 2}',
        "a 5000-digit number": b'{"v": ' + b"9" * 5000 + b"}",
        "deep nesting": b"[" * 200_000,
    }
    for why, body in bad.items():
        r = post_layout(client, pid, body)
        assert r.status_code == 422 and r.json()["error"], why
    assert "isn't in this plan" in post_layout(client, pid, bad["foreign design"]).json()["error"]
    assert post_layout(client, pid, b"{nope").json()["error"] == "That layout isn't valid JSON."
    r = post_layout(client, pid, b" " * (300 * 1024))
    assert r.status_code == 413 and r.json() == {"error": "That layout is too big."}
    assert client.get(f"/free/{pid}/layout").status_code == 405
    assert post_layout(client, pid, lay(), origin="https://evil.example").status_code == 403
    assert params(pid) == before                                      # none of that was stored
    assert post_layout(client, 99999, lay()).status_code == 404


def test_removing_artwork_leaves_placeholders(client):
    pid, (a, b) = with_art(client, pages=2)
    post_layout(client, pid, lay(item(a), item(b, n=2), item(a, "back", 3)))
    r = client.post(f"/free/{pid}/designs/{a}/remove")
    assert r.status_code == 200 and plans.get_design(store.connect(), a) is None
    stored = params(pid)
    assert [i["design"] for i in stored["items"]] == [None, b, None]      # the boxes stay where they were, emptied
    assert stored["items"][0]["x"] == 20
    event = json.loads(r.headers["hx-trigger"])["free-layout"]
    assert event["layout"] == stored and event["token"] == v_of(client, pid)
    assert event["rev"] == rev_of(pid) == page_rev(client, pid)          # the editor's next save is based on this
    assert client.post(f"/free/{pid}/designs/{a}/remove").status_code == 404


def test_a_save_based_on_an_old_layout_is_refused(client):
    """Two tabs (or a phone and a desktop) on one plan: the one that is behind can't overwrite the other's work."""
    pid, (did,) = with_art(client)
    first = page_rev(client, pid)
    assert first == rev_of(pid)
    r = post_layout(client, pid, lay(item(did)), base=first)                       # the phone saves
    assert r.status_code == 200
    second = r.json()["rev"]
    assert second != first and second == rev_of(pid) == page_rev(client, pid)
    assert r.json()["token"] == v_of(client, pid)
    stored = params(pid)

    r = post_layout(client, pid, lay(item(did, x=99)), base=first)                 # the desktop tab, still on the old one
    assert r.status_code == 409
    assert r.json() == {"error": "This layout was changed in another tab or on another device. Tap Reload to see it.", "stale": True}
    assert params(pid) == stored
    r = post_layout(client, pid, lay(item(did, x=99)), base=None)                  # no base at all: refused too
    assert r.status_code == 428 and r.json()["stale"] is True and params(pid) == stored
    assert "Tap Freeform at the top" in r.json()["error"]                          # no browser reload button in the home-screen app
    assert post_layout(client, pid, lay(item(did, x=99)), base=f'"{second}"').status_code == 200   # an ETag's quotes are fine

    client.post(f"/free/{pid}/upload", files=[("files", ("more.pdf", art_pdf(w=30), "application/pdf"))])
    client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert rev_of(pid) == web_free.layout_rev(params(pid))                          # uploads and prints don't move it
    r = client.get(f"/free/{pid}/layout.json")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"rev": rev_of(pid), "token": v_of(client, pid), "layout": params(pid)}
    assert client.get("/free/99999/layout.json").status_code == 404


def test_art_pictures_are_capped_in_pixels_not_just_dpi(client):
    pid = open_plan(client)
    upload(client, pid, "banner.pdf", art_pdf(w=1000, h=400))                 # 1 m wide: 5906 px at 150 dpi
    (d,) = plans.designs(store.connect(), pid)
    png = client.get(f"/free/{pid}/art/{d['id']}.png", params={"dpi": 150})
    pix = pymupdf.Pixmap(png.content)
    assert png.status_code == 200 and max(pix.width, pix.height) <= 3000 and pix.width > 2900
    small = pymupdf.Pixmap(client.get(f"/free/{pid}/art/{d['id']}.png", params={"dpi": 30}).content)
    assert abs(small.width - 1000 / 25.4 * 30) < 1                            # under the cap the dpi is as asked


def test_other_plans_say_back_to_do_only_when_there_is_a_back(client):
    front_only, (a,) = with_art(client)
    post_layout(client, front_only, lay(item(a)))
    client.post(f"/free/{front_only}/print", data={"side": "front", "v": v_of(client, front_only)})
    both = int(client.post("/free/new", follow_redirects=False).headers["location"].rsplit("/", 1)[1])
    upload(client, both)
    (b,) = [d["id"] for d in plans.designs(store.connect(), both)]
    post_layout(client, both, lay(item(b), item(b, "back", 2)))
    client.post(f"/free/{both}/print", data={"side": "front", "v": v_of(client, both)})
    fresh = int(client.post("/free/new", follow_redirects=False).headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/free/{fresh}").text

    def said(pid):
        return re.search(rf'href="/free/{pid}">[^<]*</a>\s*<small class="muted">([^<]*)</small>', page).group(1)
    assert said(front_only) == "printed" and said(both) == "back to do"


def test_front_tab_says_when_its_sheet_is_already_printed(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did), item(did, "back", 2)))
    note = "The front is printed; changes here aren't on that sheet."
    shown = re.compile(r'<p id="ff-printed"[^>]*>')
    assert "hidden" in shown.search(client.get(f"/free/{pid}").text).group(0)          # nothing printed yet
    r = client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    tag = shown.search(r.text).group(0)
    assert 'hx-swap-oob="true"' in tag and "hidden" not in tag and note in r.text       # the print reply shows it at once
    tag = shown.search(client.get(f"/free/{pid}").text).group(0)
    assert "hidden" not in tag
    r = client.post(f"/free/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert "hidden" in shown.search(r.text).group(0)                                     # both sides done: gone again


def test_layout_json_hands_back_what_the_editor_sent(client):
    """The editor tells its own earlier save from another tab's by comparing layout.json's layout with what it sent
    (keys sorted, 5 and 5.0 the same): so the stored layout must be the sent one, nothing added, dropped or changed."""
    pid, (did,) = with_art(client)
    sent = lay(item(did, x=12.345, rot=30.5, crop={"l": 0.1, "t": 0, "r": 0.2, "b": 0}, border={"w": 0.5, "color": "#a1b2c3"}),
               item(None, "back", 2, z=7), item(did, n=3, x=-4, y=250))
    r = post_layout(client, pid, sent)
    now = client.get(f"/free/{pid}/layout.json").json()
    assert now["layout"] == sent and now["rev"] == r.json()["rev"] == rev_of(pid)   # == as in JS: 20 and 20.0 are equal
    client.post(f"/free/{pid}/designs/{did}/remove")                                  # a change made by the server
    now = client.get(f"/free/{pid}/layout.json").json()
    assert now["layout"] == params(pid) and now["rev"] == rev_of(pid) and all(i["design"] is None for i in now["layout"]["items"])


def test_print_front_then_back(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did), item(did, "back", 2)))
    r = client.post(f"/free/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert "Print the front first" in r.text and client.printed == []

    r = client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert r.status_code == 200 and "Front sent to the printer" in r.text
    assert "Turn the sheet over like a page of a book" in r.text and "1 item" in r.text
    (dest, kw), = client.printed
    assert kw == {"mono": False, "profile": "matte"} and dest.name.startswith(f"rm-free-{pid}-front-") and dest.exists()
    assert "rmlabels-plan" in pymupdf.open(dest).metadata["keywords"]
    job = store.latest_job(store.connect())
    assert (job["plan_id"], job["side"], job["labels"], job["cups_job"]) == (pid, "front", 1, 654)
    assert plans.get(store.connect(), pid)["progress"] == {"front": 1}
    assert f'id="free-v" name="v" value="{v_of(client, pid)}"' in r.text     # the reply carries the new token

    r = client.post(f"/free/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert r.status_code == 200 and "Back sent to the printer" in r.text
    assert client.printed[1][0].name.startswith(f"rm-free-{pid}-back-")
    assert plans.get(store.connect(), pid)["progress"] == {"front": 1, "back": 1}


def test_print_refuses_an_empty_side_and_render_warnings(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did), item(None, "back", 2)))
    r = client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert r.status_code == 200
    r = client.post(f"/free/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert "Nothing to print on the back" in r.text and len(client.printed) == 1
    with store.session() as db:
        db.execute("UPDATE plan_designs SET front_path = '/nowhere/gone.pdf'")
        db.commit()
    r = client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert "Nothing was printed" in r.text and "the file is missing" in r.text and len(client.printed) == 1
    assert client.post(f"/free/{pid}/print", data={"side": "up"}).status_code == 404


def test_stale_token_prints_nothing(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did)))
    stale = v_of(client, pid)
    post_layout(client, pid, lay(item(did, x=30)))
    r = client.post(f"/free/{pid}/print", data={"side": "front", "v": stale})
    assert r.status_code == 409 and "This layout changed since you looked, so nothing was printed" in r.text
    assert client.printed == [] and store.latest_job(store.connect()) is None
    assert 'id="free-v"' not in r.text            # the editor's token isn't swapped for the stored layout's
    assert client.get(f"/free/{pid}/preview/front.png", params={"v": stale}).status_code == 409


def test_free_print_copies_to_cards(client):
    from rmlabels.layout import CardParams
    pid, dids = with_art(client, pages=2)
    post_layout(client, pid, lay(item(dids[0]), item(dids[1], n=2)))
    client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    db = store.connect()
    job, source = store.latest_job(db)["id"], plans.get(db, pid)
    h = client.get("/history").text
    assert "Copy to Cards" in h and "Copy to Freeform" not in h and "Open again in Labels" not in h
    r = client.post(f"/history/{job}/copy", follow_redirects=False)
    assert r.status_code == 303
    new = int(re.fullmatch(r"/cards/(\d+)", r.headers["location"]).group(1))         # no notes: nothing was left out
    plan = plans.get(db, new)
    assert plan["mode"] == "cards" and plan["params"] == CardParams().to_dict() and plan["name"] == source["name"]
    mine, theirs = plans.designs(db, new), plans.designs(db, pid)
    assert [(d["name"], d["front_path"], d["front_index"], d["back_path"]) for d in mine] == [
        (d["name"], d["front_path"], d["front_index"], None) for d in theirs]           # the same files, shared not copied
    assert plans.get(db, pid) == source and len(theirs) == 2                           # the Freeform plan is untouched
    assert client.get(r.headers["location"]).status_code == 200


def test_history_names_freeform_plans(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did), item(did, n=2)))
    client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    h = client.get("/history").text
    assert "Freeform:" in h and f'href="/free/{pid}"' in h and "2 items · front" in h
    assert "/cards/" not in h and "Cards:" not in h


def test_preview_png_and_sheet_pdf(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did)))
    v = v_of(client, pid)
    r = client.get(f"/free/{pid}/preview/front.png", params={"v": v, "dpi": 40})
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert client.get(f"/free/{pid}/preview/back.png", params={"v": v}).status_code == 404    # nothing on the back
    assert client.get(f"/free/{pid}/preview/sideways.png").status_code == 404
    r = client.get(f"/free/{pid}/sheet.pdf", params={"side": "front"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    pdf = pymupdf.open(stream=r.content)
    assert len(pdf) == 1 and abs(pdf[0].rect.width - 595) < 2
    assert client.get(f"/free/{pid}/sheet.pdf", params={"side": "back"}).status_code == 404


def test_new_rename_and_put_away(client):
    pid = open_plan(client)
    r = client.post("/free/new", follow_redirects=False)
    new = int(r.headers["location"].rsplit("/", 1)[1])
    assert r.status_code == 303 and new != pid and plans.get(store.connect(), new)["mode"] == "free"
    assert f"/free/{pid}" in client.get(f"/free/{new}").text          # listed under Other plans
    assert client.post(f"/free/{new}/rename", data={"name": " Stickers "}).status_code == 204
    assert plans.get(store.connect(), new)["name"] == "Stickers"
    r = client.post(f"/free/{new}/archive", headers={"hx-request": "true"})
    assert r.status_code == 204 and r.headers["hx-redirect"] == "/free"
    assert client.get(f"/free/{new}").status_code == 404
    cards = plans.create(store.connect(), "cards", "Cards", {})
    assert client.get(f"/free/{cards}").status_code == 404            # a Cards plan isn't a Freeform one


def test_print_failures_are_reported_and_not_counted(client, monkeypatch):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did)))
    with monkeypatch.context() as m:
        m.setattr(core, "print_sheet", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("printer on fire")))
        r = client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert r.status_code == 502 and "Printing failed: printer on fire" in r.text
    assert plans.get(store.connect(), pid)["progress"] == {} and store.latest_job(store.connect()) is None

    monkeypatch.setattr(store, "record_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    r = client.post(f"/free/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert r.status_code == 500 and "It was sent to the printer, but I couldn&#39;t save that (disk full)" in r.text
    assert len(client.printed) == 1                                   # it did go to CUPS


# ── templates ─────────────────────────────────────────────────────────────────
def save_tpl(client, pid, name="Cards", kind="full", **kw):
    return client.post(f"/free/{pid}/templates", data={"name": name, "kind": kind}, **kw)


def new_plan_of(r) -> int:
    assert r.status_code == 303, r.text
    return int(re.fullmatch(r"/free/(\d+)(\?.*)?", r.headers["location"]).group(1))


def test_full_template_recreates_the_artwork_in_a_new_plan(client):
    pid, dids = with_art(client, pages=2)
    sent = lay(item(dids[0], rot=30), item(dids[1], "back", 2, x=5), item(None, n=3), item(dids[0], n=4, z=9))
    assert post_layout(client, pid, sent).status_code == 200
    r = save_tpl(client, pid, "  Business cards  ")
    assert r.status_code == 200 and "Business cards" in r.text and "2 pieces of artwork" in r.text
    db = store.connect()
    (t,) = plans.templates(db, "free")
    assert t["kind"] == "full" and t["name"] == "Business cards"
    assert t["payload"]["layout"] == FreeLayout.from_dict(sent).to_dict()
    assert set(t["payload"]["art"]) == {str(d) for d in dids}                          # art listed once however often it is used
    assert set(t["payload"]["art"][str(dids[0])]) == {"sha", "path", "index", "name"}

    r = client.post(f"/free/templates/{t['id']}/apply", follow_redirects=False)
    new = new_plan_of(r)
    assert new != pid and "note=" not in r.headers["location"]
    plan = plans.get(db, new)
    assert plan["mode"] == "free" and plan["name"] == "Business cards"
    mine = plans.designs(db, new)
    assert len(mine) == 2 and not {d["id"] for d in mine} & set(dids)
    assert [(d["front_sha"], d["front_index"]) for d in mine] == [(d["front_sha"], d["front_index"]) for d in plans.designs(db, pid)]
    remap = {dids[0]: mine[0]["id"], dids[1]: mine[1]["id"]}
    lay_new = FreeLayout.from_dict(plan["params"], {d["id"] for d in mine})              # still valid for the new plan
    want = [dict(i, design=remap.get(i["design"])) for i in FreeLayout.from_dict(sent).to_dict()["items"]]
    assert lay_new.to_dict()["items"] == want
    assert params(pid) == FreeLayout.from_dict(sent).to_dict() and len(plans.designs(db, pid)) == 2   # the first plan is untouched
    assert client.get(f"/free/{new}").status_code == 200
    r = client.post(f"/free/templates/{t['id']}/apply", headers={"hx-request": "true"})
    assert r.status_code == 204 and re.fullmatch(r"/free/\d+", r.headers["hx-redirect"])     # always a fresh plan


def test_positions_template_gives_empty_boxes(client):
    pid, (did,) = with_art(client)
    sent = lay(item(did, rot=10), item(did, "back", 2))
    post_layout(client, pid, sent)
    assert "empty boxes" in save_tpl(client, pid, "Layout", "positions").text
    (t,) = plans.templates(store.connect(), "free")
    assert t["kind"] == "positions" and "art" not in t["payload"]
    assert [i["design"] for i in t["payload"]["layout"]["items"]] == [None, None]
    new = new_plan_of(client.post(f"/free/templates/{t['id']}/apply", follow_redirects=False))
    db = store.connect()
    assert plans.designs(db, new) == []
    items = plans.get(db, new)["params"]["items"]
    assert [i["design"] for i in items] == [None, None] and [i["rot"] for i in items] == [10, 0]
    assert [(i["x"], i["y"], i["w"], i["h"]) for i in items] == [(20, 21, 60, 40), (20, 22, 60, 40)]
    page = client.get(f"/free/{new}").text
    assert "2 empty box(es) won&#39;t print." in page                                  # the editor warns about them


def test_missing_art_file_becomes_a_placeholder_with_a_note(client):
    pid, dids = with_art(client, pages=2)
    post_layout(client, pid, lay(item(dids[0]), item(dids[1], n=2)))
    save_tpl(client, pid, "Gone")
    db = store.connect()
    (t,) = plans.templates(db, "free")
    gone = {**t["payload"]["art"][str(dids[1])], "path": "/nonexistent/lost <b>file</b>.pdf", "name": "lost.pdf"}
    db.execute("UPDATE templates SET payload = ? WHERE id = ?",
               (json.dumps({**t["payload"], "art": {**t["payload"]["art"], str(dids[1]): gone}}), t["id"]))
    db.commit()
    r = client.post(f"/free/templates/{t['id']}/apply", follow_redirects=False)
    new = new_plan_of(r)
    assert "note=" in r.headers["location"]
    mine = plans.designs(db, new)
    assert len(mine) == 1                                                              # only the file that exists came back
    assert [i["design"] for i in plans.get(db, new)["params"]["items"]] == [mine[0]["id"], None]
    page = client.get(r.headers["location"]).text
    assert "lost.pdf" in page and "1 empty box" in page and 'class="flash error"' in page
    r = client.get(f"/free/{new}?note=%3Cmarquee%3Ehi%3C/marquee%3E")
    assert "<marquee>" not in r.text and "&lt;marquee&gt;hi" in r.text                  # a note from the URL is escaped
    assert "x" * 301 not in client.get(f"/free/{new}?note={'x' * 400}").text           # and bounded
    assert 'class="flash' not in client.get(f"/free/{new}").text                       # shown only when asked for


def test_delete_template(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did)))
    save_tpl(client, pid, "One")
    save_tpl(client, pid, "Two", "positions")
    db = store.connect()
    one, two = sorted(plans.templates(db, "free"), key=lambda t: t["name"] != "One")
    assert f'hx-post="/free/templates/{one["id"]}/delete"' in client.get(f"/free/{pid}").text and 'data-arm="Tap again to delete"' in client.get(f"/free/{pid}").text
    r = client.post(f"/free/templates/{one['id']}/delete", data={"pid": pid})
    assert r.status_code == 200 and "One" not in r.text and "Two" in r.text
    assert [t["name"] for t in plans.templates(db, "free")] == ["Two"]
    assert client.post(f"/free/templates/{one['id']}/delete", data={"pid": pid}).status_code == 404
    assert client.post(f"/free/templates/{one['id']}/apply").status_code == 404


def test_templates_are_per_mode(client):
    pid, (did,) = with_art(client)
    db = store.connect()
    cards = plans.save_template(db, "Cards only", "cards", "full", {"params": {}, "designs": []})
    own = plans.save_template(db, "Mine", "free", "positions", {"layout": FreeLayout.default().to_dict()})
    page = client.get(f"/free/{pid}").text
    assert "Mine" in page and "Cards only" not in page
    assert client.post(f"/free/templates/{cards}/apply").status_code == 404           # not a Freeform template
    assert client.post(f"/free/templates/{cards}/delete", data={"pid": pid}).status_code == 404
    assert plans.get_template(db, cards) is not None
    assert plans.get_template(db, own)["name"] == "Mine"


def test_template_save_checks_its_input(client):
    pid, (did,) = with_art(client)
    post_layout(client, pid, lay(item(did)))
    r = save_tpl(client, pid, "x", "everything", headers={"hx-request": "true"})
    assert r.status_code == 422 and "full or positions" in r.text and r.headers["hx-retarget"] == "#toast"
    assert client.post(f"/free/{pid}/templates", data={"name": "x"}).status_code == 422
    assert save_tpl(client, 99999).status_code == 404
    assert plans.templates(store.connect(), "free") == []
    assert save_tpl(client, pid, "  ").status_code == 200
    assert save_tpl(client, pid, "n" * 200).status_code == 200
    names = sorted(t["name"] for t in plans.templates(store.connect(), "free"))
    assert names == ["Untitled", "n" * 80]


def raw_template(name, payload: str, kind="full") -> int:
    db = store.connect()
    cur = db.execute("INSERT INTO templates (name, mode, kind, payload, created_at) VALUES (?, 'free', ?, ?, 'now')", (name, kind, payload))
    db.commit()
    return cur.lastrowid


def test_a_template_with_the_wrong_layout_version_is_refused(client):
    pid = open_plan(client)
    bad = raw_template("Old", json.dumps({"layout": {**FreeLayout.default().to_dict(), "v": 2}, "art": {}}))
    nolayout = raw_template("Hollow", json.dumps({"art": {}}))
    page = client.get(f"/free/{pid}").text
    assert "Old" in page and "Hollow" in page and page.count("Use</button>") == 1     # the old one can be tried; the hollow one can't
    assert page.count("can&#39;t be read") == 1
    before = len(plans.recent(store.connect(), "free"))
    for tid in (bad, nolayout):
        r = client.post(f"/free/templates/{tid}/apply", headers={"hx-request": "true"})
        assert r.status_code == 422 and "That template can&#39;t be read." in r.text
    assert len(plans.recent(store.connect(), "free")) == before           # no half-made plan is left behind


def test_a_template_that_is_not_even_json_does_not_break_the_tab(client):
    pid = open_plan(client)
    good = plans.save_template(store.connect(), "Fine", "free", "positions", {"layout": FreeLayout.default().to_dict()})
    broken = raw_template("Broken", "{not json")
    notobj = raw_template("Scalar", "42")
    r = client.get(f"/free/{pid}")
    assert r.status_code == 200 and "Broken" in r.text and "Fine" in r.text
    assert r.text.count("can&#39;t be read") == 2                          # both marked unreadable, the good one isn't
    for tid in (broken, notobj):
        assert 400 <= client.post(f"/free/templates/{tid}/apply").status_code < 500
    assert client.post(f"/free/templates/{good}/apply", follow_redirects=False).status_code == 303
    for tid in (broken, notobj):
        r = client.post(f"/free/templates/{tid}/delete", data={"pid": pid})
        assert r.status_code == 200 and "Broken" not in r.text
    assert [t["name"] for t in plans.templates(store.connect(), "free")] == ["Fine"]
