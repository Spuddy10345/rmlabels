import json

import pytest

from rmlabels import plans, store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "plans.db")
    with store.session() as db:
        yield db


def art(n=0, name="front.pdf"):
    return {"sha": f"sha{n}", "path": f"/files/sha{n}.pdf", "index": n, "name": name}


def test_current_plan_is_made_once_then_reopened(db):
    a = plans.current(db, "cards", "Business cards", {"gutter": 2})
    b = plans.current(db, "cards", "Business cards", {"gutter": 2})
    assert a["id"] == b["id"] and a["params"] == {"gutter": 2} and a["progress"] == {}
    assert plans.current(db, "free", "Collage", {})["id"] != a["id"]          # each tab has its own


def test_the_most_recently_touched_plan_is_the_one_that_opens(db):
    first = plans.create(db, "cards", "one", {})
    second = plans.create(db, "cards", "two", {})
    assert plans.current(db, "cards", "x", {})["id"] == second
    db.execute("UPDATE plans SET updated_at = '2999-01-01T00:00:00' WHERE id = ?", (first,))
    assert plans.current(db, "cards", "x", {})["id"] == first
    plans.archive(db, first)
    assert plans.current(db, "cards", "x", {})["id"] == second
    assert [p["id"] for p in plans.recent(db, "cards")] == [second]


def test_progress_survives_and_resets(db):
    pid = plans.create(db, "cards", "c", {})
    plans.bump_progress(db, pid, "front")
    plans.bump_progress(db, pid, "front", 2)
    plans.bump_progress(db, pid, "back")
    assert plans.get(db, pid)["progress"] == {"front": 3, "back": 1}
    plans.reset_progress(db, pid)
    assert plans.get(db, pid)["progress"] == {}


def test_designs_keep_order_sides_and_copies(db):
    pid = plans.create(db, "cards", "c", {})
    d1 = plans.add_design(db, pid, "Alice", art(1), art(2, "back.pdf"), copies=5)
    d2 = plans.add_design(db, pid, "Bob", art(3))
    assert [d["name"] for d in plans.designs(db, pid)] == ["Alice", "Bob"]
    assert plans.get_design(db, d2, plan_id=pid + 1) is None                  # another plan's design isn't reachable
    plans.set_copies(db, d2, 4)
    plans.set_back(db, d2, art(9, "logo.png"))
    got = plans.get_design(db, d2)
    assert got["copies"] == 4 and got["back_path"].endswith("sha9.pdf") and got["back_name"] == "logo.png"
    assert plans.swap_sides(db, d1) and plans.get_design(db, d1)["front_name"] == "back.pdf"
    assert not plans.swap_sides(db, plans.add_design(db, pid, "Solo", art(5)))  # nothing to swap with
    plans.set_back(db, d2, None)
    assert plans.get_design(db, d2)["back_path"] is None
    plans.remove_design(db, d1)
    assert [d["name"] for d in plans.designs(db, pid)] == ["Bob", "Solo"]


def test_token_changes_with_anything_a_print_would_depend_on(db):
    pid = plans.create(db, "cards", "c", {"gutter": 2})
    plans.add_design(db, pid, "A", art(1))
    t = plans.token(plans.get(db, pid), plans.designs(db, pid))
    assert t == plans.token(plans.get(db, pid), plans.designs(db, pid))
    plans.set_params(db, pid, {"gutter": 3})
    assert plans.token(plans.get(db, pid), plans.designs(db, pid)) != t
    t2 = plans.token(plans.get(db, pid), plans.designs(db, pid))
    plans.bump_progress(db, pid, "front")
    assert plans.token(plans.get(db, pid), plans.designs(db, pid)) != t2     # printing the front changes what "Print" means
    assert plans.token(plans.get(db, pid), plans.designs(db, pid), extra=0.2) != plans.token(plans.get(db, pid), plans.designs(db, pid))


def test_templates_round_trip(db):
    tid = plans.save_template(db, "  Collage  ", "free", "positions", {"items": [{"x": 1.5}]})
    plans.save_template(db, "Cards", "cards", "full", {})
    got = plans.get_template(db, tid)
    assert got["name"] == "Collage" and got["payload"] == {"items": [{"x": 1.5}]} and got["kind"] == "positions"
    assert [t["name"] for t in plans.templates(db, "free")] == ["Collage"]
    plans.delete_template(db, tid)
    assert plans.templates(db, "free") == []


def test_plan_jobs_are_linked_in_the_jobs_table(db, tmp_path):
    pid = plans.create(db, "cards", "c", {})
    job = store.record_job(db, [], tmp_path / "s.pdf", 1, 10, 1, False, plan_id=pid, side="back", sheet_no=2)
    row = store.get_job(db, job)
    assert (row["plan_id"], row["side"], row["sheet_no"], row["used_before"]) == (pid, "back", 2, None)
