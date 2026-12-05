import re

import pymupdf
import pytest
from fastapi.testclient import TestClient

from rmlabels import core, plans, store, web
from rmlabels.core import MM


def card_pdf(front=(1, 0, 0), back=(0, 0.6, 0), w=85, h=55):
    """A 2-page card PDF (front, back) as bytes."""
    doc = pymupdf.open()
    for colour in (front, back) if back else (front,):
        page = doc.new_page(width=w * MM, height=h * MM)
        page.draw_rect(page.rect, color=None, fill=colour)
    return doc.tobytes()


@pytest.fixture
def client(monkeypatch):
    with store.session() as db:
        for table in ("plans", "plan_designs", "templates"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM jobs")
        db.execute("DELETE FROM settings WHERE key = 'plan_cal'")
        db.commit()
    printed = []
    monkeypatch.setattr(core, "print_sheet", lambda dest, **kw: printed.append((dest, kw)) or 321)
    c = TestClient(web.app)
    c.printed = printed
    return c


def add(client, name="alice.pdf", data=None, path="/cards"):
    page = client.get(path)
    pid = int(re.search(r"/cards/(\d+)/upload", page.text).group(1))
    r = client.post(f"/cards/{pid}/upload", files=[("files", (name, data or card_pdf(), "application/pdf"))])
    return pid, r


def v_of(client, pid):
    return re.search(r'id="cards-v" name="v" value="(\w+)"', client.get(f"/cards/{pid}").text).group(1)


def test_page_opens_on_a_saved_plan_and_shows_the_cards_tab(client):
    r = client.get("/cards")
    assert r.status_code == 200 and "Add card artwork" in r.text and 'aria-current="page">Cards' in r.text
    assert "Nothing added yet" in r.text
    assert client.get("/cards").text.count("/cards/") and re.search(r"/cards/(\d+)/upload", r.text)
    assert 'aria-current="page">Labels' in client.get("/").text


def test_a_two_page_pdf_becomes_one_card_with_a_front_and_a_back(client):
    same = card_pdf()
    pid, r = add(client, data=same)
    assert r.status_code == 200 and "alice (front and back)" in r.text and "10 cards per sheet" in r.text
    assert "own back" in r.text and "2 across × 5 down" in r.text and "9 cuts a sheet" in r.text
    (d,) = plans.designs(store.connect(), pid)
    assert d["front_index"] == 0 and d["back_index"] == 1 and d["front_path"] == d["back_path"]
    assert "already added" in add(client, data=same)[1].text                      # the same file twice is one design


def test_separate_back_and_swap(client):
    pid, _ = add(client, data=card_pdf(back=None))
    assert "blank back" in client.get(f"/cards/{pid}").text
    did = plans.designs(store.connect(), pid)[0]["id"]
    r = client.post(f"/cards/{pid}/designs/{did}/back", files={"file": ("back.pdf", card_pdf((0, 0, 1), None), "application/pdf")})
    assert "Back added" in r.text and "own back" in r.text
    d = plans.get_design(store.connect(), did)
    assert d["back_name"] == "back.pdf"
    client.post(f"/cards/{pid}/designs/{did}/swap")
    assert plans.get_design(store.connect(), did)["front_name"] == "back.pdf"
    client.post(f"/cards/{pid}/designs/{did}/back/remove")
    assert plans.get_design(store.connect(), did)["back_path"] is None
    assert "no back to swap" in client.post(f"/cards/{pid}/designs/{did}/swap").text


def test_shared_back_covers_designs_without_one(client):
    pid, _ = add(client, data=card_pdf(back=None))
    r = client.post(f"/cards/{pid}/back", files={"file": ("logo.png", card_pdf(back=None), "application/pdf")})
    assert "will be the back of every card" in r.text and "shared back" in r.text
    assert client.get(f"/cards/{pid}/art/1/back.png").status_code in (200, 404)
    assert client.post(f"/cards/{pid}/back/remove").status_code == 200
    assert "shared_back" not in plans.get(store.connect(), pid)["params"]


def test_bad_uploads_are_refused_with_a_reason(client):
    pid, r = add(client, name="notes.txt", data=b"hello")
    assert "a PDF or image" in r.text
    r = client.post(f"/cards/{pid}/upload", files=[("files", ("broken.pdf", b"%PDF-1.4 nope", "application/pdf"))])
    assert "broken.pdf" in r.text and plans.designs(store.connect(), pid) == []
    assert "Choose a file first" in client.post(f"/cards/{pid}/upload").text


def test_previews_and_pdfs_render_both_sides_and_stale_versions_are_refused(client):
    pid, _ = add(client)
    v = v_of(client, pid)
    for side in ("front", "back"):
        r = client.get(f"/cards/{pid}/preview/{side}.png", params={"v": v})
        assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
        pdf = pymupdf.open(stream=client.get(f"/cards/{pid}/sheet.pdf", params={"side": side}).content)
        assert len(pdf) == 1 and abs(pdf[0].rect.width - 595) < 2
    assert client.get(f"/cards/{pid}/preview/front.png", params={"v": "stale"}).status_code == 409
    assert client.get(f"/cards/{pid}/preview/sideways.png").status_code == 404
    assert client.get(f"/cards/{pid}/art/1/front.png").status_code in (200, 404)


def test_the_whole_run_front_then_flip_prompt_then_back(client):
    pid, _ = add(client)
    r = client.post(f"/cards/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert "Print the front first" in r.text and client.printed == []

    r = client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert r.status_code == 200 and "Front sent to the printer" in r.text and "Now turn the sheet over" in r.text
    assert r.headers["hx-trigger"] == "cards-printed"
    (dest, kw), = client.printed
    assert kw == {"mono": False, "profile": "matte"} and dest.name.startswith(f"rm-cards-{pid}-front-") and dest.exists()
    assert plans.get(store.connect(), pid)["progress"] == {"front": 1}
    assert "Turn the sheet over like a page of a book" in r.text and "Print back" in r.text

    r = client.post(f"/cards/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert "Back sent to the printer" in r.text and "Both sides are printed" in r.text
    assert client.printed[1][0].name.startswith(f"rm-cards-{pid}-back-")
    assert plans.get(store.connect(), pid)["progress"] == {"front": 1, "back": 1}

    h = client.get("/history").text                                   # plan prints show up, linked to their plan
    assert "10 cards · back" in h and "10 cards · front" in h and f'href="/cards/{pid}"' in h and "Open the plan" in h


def test_printed_sheets_are_valid_pdfs_with_the_plan_mark(client):
    pid, _ = add(client)
    client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    doc = pymupdf.open(client.printed[0][0])
    assert "rmlabels-plan" in doc.metadata["keywords"] and len(doc) == 1


def test_several_sheets_need_as_many_backs_before_it_is_done(client):
    pid, _ = add(client)
    for _ in range(3):
        client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    r = client.get(f"/cards/{pid}")
    assert "3 sheets" in r.text and "Now turn the sheets over" in r.text and "3 backs still to print" in r.text
    client.post(f"/cards/{pid}/print", data={"side": "back", "v": v_of(client, pid)})
    assert "2 backs still to print" in client.get(f"/cards/{pid}").text


def test_a_finished_batch_starts_fresh_when_the_front_is_printed_again(client):
    pid, _ = add(client)
    for side in ("front", "back", "front"):
        client.post(f"/cards/{pid}/print", data={"side": side, "v": v_of(client, pid)})
    assert plans.get(store.connect(), pid)["progress"] == {"front": 1}


def test_layout_is_locked_between_front_and_back_but_other_things_are_not(client):
    pid, _ = add(client)
    client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    before = plans.get(store.connect(), pid)["params"]
    r = client.post(f"/cards/{pid}/params", data={"size": "us", "gutter": "2", "margin": "3"})
    assert "layout is locked" in r.text and plans.get(store.connect(), pid)["params"] == before
    did = plans.designs(store.connect(), pid)[0]["id"]
    assert "locked" in client.post(f"/cards/{pid}/designs/{did}/copies", data={"copies": "3"}).text
    assert "locked" in client.post(f"/cards/{pid}/designs/{did}/remove").text
    assert "locked" in add(client)[1].text
    r = client.post(f"/cards/{pid}/params", data={"size": "uk", "gutter": "2", "margin": "3", "fit": "contain", "marks": "1"})
    assert "locked" not in r.text and plans.get(store.connect(), pid)["params"]["fit"] == "contain"   # artwork fit doesn't move cards
    client.post(f"/cards/{pid}/restart")
    r = client.post(f"/cards/{pid}/params", data={"size": "us", "gutter": "2", "margin": "3"})
    assert plans.get(store.connect(), pid)["params"]["size"] == "us"


def test_settings_change_the_grid_and_bad_ones_are_refused_without_saving(client):
    pid, _ = add(client)
    r = client.post(f"/cards/{pid}/params", data={"size": "custom", "card_w": "60", "card_h": "40", "gutter": "2", "margin": "3"})
    assert "18 cards per sheet" in r.text
    for bad in ({"gutter": "nan"}, {"gutter": "-3"}, {"margin": "1"}, {"cols": "9"}, {"size": "huge"}, {"card_w": "x", "size": "custom"}):
        r = client.post(f"/cards/{pid}/params", data={"size": "uk", "gutter": "2", "margin": "3", **bad})
        assert "Not saved" in r.text, bad
    assert plans.get(store.connect(), pid)["params"]["card_w"] == 60.0     # still what was last accepted
    r = client.post(f"/cards/{pid}/params", data={"size": "custom", "card_w": "180", "card_h": "100", "gutter": "2", "margin": "20"})
    assert "fit on the sheet" in r.text and "Not saved" in r.text


def test_copies_split_the_sheet_between_designs(client):
    pid, _ = add(client, "a.pdf")
    add(client, "b.pdf", card_pdf((0, 0, 1), (1, 1, 0)))
    a, b = plans.designs(store.connect(), pid)
    r = client.post(f"/cards/{pid}/designs/{a['id']}/copies", data={"copies": "4"})
    assert "4 on the sheet" in r.text and "6 on the sheet" in r.text and "2 designs" in r.text
    assert "Copies must be between" in client.post(f"/cards/{pid}/designs/{a['id']}/copies", data={"copies": "9999"}).text


def test_stale_tab_cannot_print_a_changed_plan(client):
    pid, _ = add(client)
    stale = v_of(client, pid)
    client.post(f"/cards/{pid}/params", data={"size": "us", "gutter": "2", "margin": "3"})
    r = client.post(f"/cards/{pid}/print", data={"side": "front", "v": stale})
    assert r.status_code == 409 and "changed since you looked" in r.text and client.printed == []


def test_print_failure_is_reported_and_not_counted(client, monkeypatch):
    pid, _ = add(client)
    monkeypatch.setattr(core, "print_sheet", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("printer on fire")))
    r = client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert r.status_code == 502 and "printer on fire" in r.text
    assert plans.get(store.connect(), pid)["progress"] == {} and store.latest_job(store.connect()) is None


def test_a_missing_artwork_file_stops_the_print_with_the_reason(client):
    pid, _ = add(client)
    plans.designs(store.connect(), pid)
    with store.session() as db:
        db.execute("UPDATE plan_designs SET front_path = '/nowhere/gone.pdf'")
        db.commit()
    r = client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert "Nothing was printed" in r.text and "the file is missing" in r.text and client.printed == []


def test_plan_prints_never_touch_the_four_up_sheet_position(client):
    core.write_used_mask(0b0101)
    pid, _ = add(client)
    client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    assert core.read_used_mask() == 0b0101
    job = store.latest_job(store.connect())
    assert (job["plan_id"], job["side"], job["used_before"]) == (pid, "front", None)
    with store.session() as db:
        db.execute("UPDATE jobs SET state = 'failed' WHERE id = ?", (job["id"],))
        db.commit()
    r = client.post(f"/jobs/{job['id']}/undo")
    assert r.status_code == 409 and core.read_used_mask() == 0b0101
    chip = client.get(f"/jobs/{job['id']}/status").text
    assert "Undo this print" not in chip and "Print it again from the plan" in chip and "10 cards" in chip
    core.write_used_mask(0)


def test_the_plan_is_still_there_in_a_new_session_with_the_same_layout(client):
    pid, _ = add(client)
    client.post(f"/cards/{pid}/params", data={"size": "jp", "gutter": "3", "margin": "5", "flip": "short"})
    client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    other = TestClient(web.app)                                       # as if the server had restarted
    page = other.get("/cards").text                                   # the tab opens on the same plan
    assert f"/cards/{pid}/upload" in page and 'value="jp" selected' in page and 'value="short" selected' in page
    assert "Now turn the sheet over" in page and "Turn the sheet over top to bottom" in page and "alice" in page
    other.printed = []
    p = plans.get(store.connect(), pid)["params"]
    assert (p["size"], p["gutter"], p["margin"], p["flip"]) == ("jp", 3.0, 5.0, "short")


def test_new_plan_and_putting_one_away(client):
    pid, _ = add(client)
    r = client.post("/cards/new", follow_redirects=False)
    new = int(r.headers["location"].rsplit("/", 1)[1])
    assert r.status_code == 303 and new != pid and "Nothing added yet" in client.get(f"/cards/{new}").text
    assert f"/cards/{pid}" in client.get(f"/cards/{new}").text           # listed under Other plans
    r = client.post(f"/cards/{new}/archive", headers={"hx-request": "true"})
    assert r.status_code == 204 and r.headers["hx-redirect"] == "/cards"
    assert client.get(f"/cards/{new}").status_code == 404
    assert client.get("/cards/99999").status_code == 404
    assert client.post(f"/cards/{new}/rename", data={"name": "x"}).status_code == 404
    assert client.post(f"/cards/{pid}/rename", data={"name": "  Alice & Bob  "}).status_code == 204
    assert plans.get(store.connect(), pid)["name"] == "Alice & Bob"


def print_front(client, pid) -> int:
    client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    return store.latest_job(store.connect())["id"]


def history_cards(client) -> dict[int, str]:
    """Each print on the History page: {job id: its card's HTML}."""
    h = client.get("/history").text
    return {int(m.group(1)): m.group(0) for m in re.finditer(r'<form class="card".*?/history/(\d+)/sheet\.pdf.*?</form>', h, re.DOTALL)}


def test_card_print_copies_to_freeform(client):
    from rmlabels.layout import FreeLayout
    pid, _ = add(client)                                                               # alice: front and back
    add(client, "bob.pdf", card_pdf((0, 0, 1), None), path=f"/cards/{pid}")             # bob: front only
    job = print_front(client, pid)
    db = store.connect()
    source, theirs = plans.get(db, pid), plans.designs(db, pid)
    r = client.post(f"/history/{job}/copy", follow_redirects=False)
    assert r.status_code == 303
    m = re.fullmatch(r"/free/(\d+)\?info=(.*)", r.headers["location"])          # a hint only: nothing was left out
    new = int(m.group(1))
    plan = plans.get(db, new)
    assert plan["mode"] == "free" and plan["params"] == FreeLayout.default().to_dict() and plan["name"] == source["name"]
    alice, bob = theirs
    assert [(d["name"], d["front_path"], d["front_index"], d["back_path"]) for d in plans.designs(db, new)] == [
        ("alice", alice["front_path"], 0, None), ("alice (back)", alice["back_path"], 1, None),
        ("bob", bob["front_path"], 0, None)]                                         # the same files, shared not copied
    assert "Tap each artwork to put it on the sheet." in client.get(r.headers["location"]).text
    assert plans.get(db, pid) == source and plans.designs(db, pid) == theirs           # the Cards plan is untouched


def test_copy_to_freeform_takes_the_shared_back(client):
    from pathlib import Path
    from urllib.parse import unquote
    pid, _ = add(client, "carol.pdf", card_pdf((0.9, 0.5, 0.1), None))
    client.post(f"/cards/{pid}/back", files={"file": ("crest.pdf", card_pdf((0.2, 0.7, 0.6), None), "application/pdf")})
    job = print_front(client, pid)
    db = store.connect()
    shared = plans.get(db, pid)["params"]["shared_back"]
    r = client.post(f"/history/{job}/copy", follow_redirects=False)
    new = int(re.match(r"/free/(\d+)", r.headers["location"]).group(1))
    assert "note=" not in r.headers["location"]
    assert [(d["name"], d["front_path"], d["front_index"]) for d in plans.designs(db, new)] == [
        ("carol", plans.designs(db, pid)[0]["front_path"], 0), ("crest (shared back)", shared["path"], 0)]
    Path(shared["path"]).unlink()                                                      # its file has gone
    r = client.post(f"/history/{job}/copy", follow_redirects=False)
    assert "Skipped crest (shared back): file missing." in unquote(r.headers["location"])
    new = int(re.match(r"/free/(\d+)", r.headers["location"]).group(1))
    assert [d["name"] for d in plans.designs(db, new)] == ["carol"]


def test_copy_of_a_plan_whose_files_are_gone_makes_nothing(client):
    from pathlib import Path
    pid, _ = add(client, "gone.pdf", card_pdf((0.1, 0.2, 0.3), (0.3, 0.2, 0.1)))
    job = print_front(client, pid)
    db = store.connect()
    Path(plans.designs(db, pid)[0]["front_path"]).unlink()
    count = db.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
    r = client.post(f"/history/{job}/copy", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/history?note=")
    assert db.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == count
    assert "Nothing to copy to Freeform" in client.get(r.headers["location"]).text
    assert client.post("/history/99999/copy", follow_redirects=False).status_code == 404


def test_history_buttons_match_the_source(client):
    with store.session() as db:
        item = store.add_text(db, "FRAGILE", "upload")
        labels = store.record_job(db, [item], web.CONFIG["out_dir"] / "x.pdf", 1, 1, 1, False)
    pid, _ = add(client)
    cards = print_front(client, pid)
    shown = history_cards(client)
    label_card, plan_card = shown[labels], shown[cards]
    for text in ("Open again in Labels", "Open in Freeform", "Open in Cards"):
        assert text in label_card and text not in plan_card
    assert f'formaction="/history/{labels}/open/free"' in label_card and f'formaction="/history/{labels}/open/cards"' in label_card
    assert "Open the plan" in plan_card and f'href="/cards/{pid}"' in plan_card and "Copy to Freeform" in plan_card
    assert "Copy to Cards" not in plan_card and "Copy to" not in label_card
    client.post(f"/cards/{pid}/archive")                                               # put away: says so, can't be opened
    plan_card = history_cards(client)[cards]
    assert f'href="/cards/{pid}"' not in plan_card and "put away" in plan_card and "disabled" in plan_card
    assert "Copy to Freeform" in plan_card                                             # but its artwork can still be copied


def test_registration_tests_print_on_plain_paper_and_are_not_part_of_the_plan(client):
    pid, _ = add(client)
    r = client.post(f"/cards/{pid}/calibrate", data={"side": "front"})
    assert "Sent the front registration test" in r.text
    (dest, kw), = client.printed
    assert kw == {"mono": True, "profile": "plain"} and "registration" in dest.name
    assert plans.get(store.connect(), pid)["progress"] == {} and store.latest_job(store.connect()) is None
    assert client.post(f"/cards/{pid}/calibrate", data={"side": "up"}).status_code == 404


def test_back_nudge_is_saved_validated_and_moves_the_back_sheet(client):
    pid, _ = add(client)
    v = v_of(client, pid)
    assert "Back page will be moved 0.6 mm across and -0.3 mm down" in client.post(f"/cards/{pid}/nudge", data={"back_dx": "0.6", "back_dy": "-0.3"}).text
    assert store.get_setting(store.connect(), "plan_cal") == {"back_dx": 0.6, "back_dy": -0.3}
    assert v_of(client, pid) != v                                     # previews and prints see it
    for bad in ("nan", "99", "left"):
        assert "Not saved" in client.post(f"/cards/{pid}/nudge", data={"back_dx": bad, "back_dy": "0"}).text
    assert store.get_setting(store.connect(), "plan_cal")["back_dx"] == 0.6


def test_cross_site_posts_to_the_cards_tab_are_refused(client):
    pid, _ = add(client)
    for url in (f"/cards/{pid}/print", f"/cards/{pid}/params", "/cards/new"):
        assert client.post(url, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.printed == []


def test_plan_sheet_fed_back_into_the_label_queue_is_not_split_as_a_four_up_sheet(client, tmp_path):
    pid, _ = add(client)
    client.post(f"/cards/{pid}/print", data={"side": "front", "v": v_of(client, pid)})
    dest = client.printed[0][0]
    doc = pymupdf.open(dest)
    assert not core.is_own_sheet(doc, dest.name, doc[0])


# ── pre-arranged sheets ───────────────────────────────────────────────────────
from test_sheets import drawn_sheet, user_like_sheet  # noqa: E402


def review_form(html: str, did: int | None = None) -> dict:
    """The values in a split review form on the page (the first one, or the one for design `did`)."""
    forms = re.findall(r'<form class="card sheet-review" hx-post="/cards/\d+/designs/(\d+)/review".*?</form>', html, re.S)
    blocks = re.findall(r'(<form class="card sheet-review".*?</form>)', html, re.S)
    block = blocks[forms.index(str(did))] if did else blocks[0]
    vals = dict(re.findall(r'name="(cols|rows|left|top|right|bottom)"[^>]*value="([^"]*)"', block))
    sel = re.search(r'<option value="(\w+)" selected', block)
    vals["layout"] = sel.group(1) if sel else "long"
    return vals


def sheet_bytes(**kw) -> bytes:
    return user_like_sheet(**kw).tobytes()


def test_a_sheet_of_cards_is_offered_for_splitting(client):
    pid, r = add(client, "gag.pdf", sheet_bytes())
    assert "gag looks like 12 cards on one sheet: check the split below" in r.text
    assert "Split into 12 cards" in r.text and "Keep as one page" in r.text
    f = review_form(r.text)
    assert (f["cols"], f["rows"]) == ("3", "4")
    (d,) = plans.designs(store.connect(), pid)
    for side in ("front", "back"):
        img = client.get(f"/cards/{pid}/designs/{d['id']}/sheet.png", params={"side": side, **f})
        assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert "Split into 12 cards" in client.get(f"/cards/{pid}").text     # the review is there on reopening too


def test_splitting_on_a_fresh_plan_uses_the_sheets_layout(client):
    pid, r = add(client, "gag.pdf", sheet_bytes())
    (d,) = plans.designs(store.connect(), pid)
    r = client.post(f"/cards/{pid}/designs/{d['id']}/split", data=review_form(r.text))
    assert r.status_code == 200 and "12 identical cards, so one design" in r.text and "Card settings now match the sheet" in r.text
    db = store.connect()
    (n,) = plans.designs(db, pid)
    assert n["front_path"] == n["back_path"] != d["front_path"] and (n["front_index"], n["back_index"]) == (0, 1)
    assert n["copies"] == 0 and n["name"] == "gag"
    p = plans.get(db, pid)["params"]
    assert p["size"] == "custom" and (p["cols"], p["rows"]) == (3, 4) and p["gutter"] == 0
    assert "3 across × 5 down" not in r.text and "12 cards per sheet" in r.text
    assert "looks like a sheet" not in r.text      # the split cards are single cards


def test_splitting_beside_other_cards_offers_the_layout(client):
    pid, _ = add(client, "alice.pdf")
    r = client.post(f"/cards/{pid}/upload", files=[("files", ("gag.pdf", sheet_bytes(), "application/pdf"))])
    sheet = [x for x in plans.designs(store.connect(), pid) if x["name"] == "gag"][0]
    r = client.post(f"/cards/{pid}/designs/{sheet['id']}/split", data=review_form(r.text))
    assert "Use this sheet's layout" in r.text and "68 × 72 mm cards, no gap, 3 across × 4 down" in r.text
    assert plans.get(store.connect(), pid)["params"]["size"] == "uk"      # not changed without asking
    r = client.post(f"/cards/{pid}/params/from-sheet", data={"apply": "1"})
    p = plans.get(store.connect(), pid)["params"]
    assert p["size"] == "custom" and p["card_w"] == 68.0 and "sheet_suggest" not in p


def test_declining_the_layout_forgets_it(client):
    pid, _ = add(client, "alice.pdf")
    r = client.post(f"/cards/{pid}/upload", files=[("files", ("gag.pdf", sheet_bytes(), "application/pdf"))])
    sheet = [x for x in plans.designs(store.connect(), pid) if x["name"] == "gag"][0]
    client.post(f"/cards/{pid}/designs/{sheet['id']}/split", data=review_form(r.text))
    r = client.post(f"/cards/{pid}/params/from-sheet", data={"apply": "0"})
    assert "Use this sheet's layout" not in r.text
    assert "sheet_suggest" not in plans.get(store.connect(), pid)["params"]


def test_keep_as_one_page_hides_the_review_and_survives_a_settings_change(client):
    pid, r = add(client, "gag.pdf", sheet_bytes())
    (d,) = plans.designs(store.connect(), pid)
    r = client.post(f"/cards/{pid}/designs/{d['id']}/whole")
    assert "Split into" not in r.text and "Split…" in r.text
    client.post(f"/cards/{pid}/params", data={"size": "jp", "gutter": "2", "margin": "3"})
    assert "Split into" not in client.get(f"/cards/{pid}").text


def test_split_by_hand_when_nothing_was_detected(client):
    pid, _ = add(client, "alice.pdf")
    (d,) = plans.designs(store.connect(), pid)
    r = client.post(f"/cards/{pid}/designs/{d['id']}/review")
    assert "Split alice into cards" in r.text and "this is a guess" in r.text
    # a sheet uploaded whole and kept whole can still be split by hand, with the numbers typed
    _, r = add(client, "gag.pdf", sheet_bytes(back=False))
    sheet = [x for x in plans.designs(store.connect(), pid) if x["name"] == "gag"][0]
    client.post(f"/cards/{pid}/designs/{sheet['id']}/whole")
    r = client.post(f"/cards/{pid}/designs/{sheet['id']}/review",
                    data={"cols": "3", "rows": "4", "left": "2", "top": "2.7", "right": "207", "bottom": "292.5"})
    f = review_form(r.text, sheet["id"])
    assert (f["cols"], f["right"]) == ("3", "207.0")
    r = client.post(f"/cards/{pid}/designs/{sheet['id']}/split", data=f)
    assert "12 identical cards, so one design" in r.text


def test_a_bad_grid_is_refused_with_the_reason(client):
    pid, r = add(client, "gag.pdf", sheet_bytes())
    (d,) = plans.designs(store.connect(), pid)
    f = {**review_form(r.text), "right": "1"}
    r = client.post(f"/cards/{pid}/designs/{d['id']}/split", data=f)
    assert "Not split" in r.text and "right edge must be right of the left" in r.text
    assert len(plans.designs(store.connect(), pid)) == 1


def test_split_is_refused_while_the_backs_are_still_to_print(client):
    pid, r = add(client, "gag.pdf", sheet_bytes())
    (d,) = plans.designs(store.connect(), pid)
    db = store.connect()
    plans.bump_progress(db, pid, "front")
    r = client.post(f"/cards/{pid}/designs/{d['id']}/split", data=review_form(r.text))
    assert "layout is locked" in r.text and len(plans.designs(db, pid)) == 1


def test_splitting_the_same_sheet_twice_adds_nothing_new(client):
    pid, _ = add(client, "alice.pdf")
    for _ in range(2):
        r = client.post(f"/cards/{pid}/upload", files=[("files", ("gag.pdf", sheet_bytes(), "application/pdf"))])
        sheet = [x for x in plans.designs(store.connect(), pid) if x["front_name"] == "gag.pdf"][0]
        r = client.post(f"/cards/{pid}/designs/{sheet['id']}/split", data=review_form(r.text, sheet["id"]))
    assert "already in the plan" in r.text
    assert [x["name"] for x in plans.designs(store.connect(), pid)] == ["alice", "gag"]


def test_different_cards_on_a_sheet_become_designs_with_their_counts(client):
    doc = drawn_sheet(names=["Alice Smith", "Bob Jones"] * 5)
    pid, r = add(client, "badges.pdf", doc.tobytes())
    (d,) = plans.designs(store.connect(), pid)
    r = client.post(f"/cards/{pid}/designs/{d['id']}/split", data=review_form(r.text))
    assert "10 cards, 2 different designs (8 repeats merged)" in r.text
    ds = plans.designs(store.connect(), pid)
    assert [(x["name"], x["copies"]) for x in ds] == [("badges card 1", 5), ("badges card 2", 5)]
