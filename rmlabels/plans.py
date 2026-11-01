"""Saved plans (Cards and Freeform jobs), their artwork, and Freeform templates. SQLite helpers only; nothing
here opens a PDF. Every function takes the caller's connection and commits its own change."""
from __future__ import annotations

import hashlib
import json

from .store import now

MODES = ("cards", "free")


def _plan(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["params"] = json.loads(d["params"])
    d["progress"] = json.loads(d["progress"])
    return d


def create(db, mode: str, name: str, params: dict) -> int:
    assert mode in MODES
    cur = db.execute("INSERT INTO plans (name, mode, params, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                     (name, mode, json.dumps(params), now(), now()))
    db.commit()
    return cur.lastrowid


def get(db, plan_id: int) -> dict | None:
    return _plan(db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone())


def current(db, mode: str, default_name: str, default_params: dict) -> dict:
    """The plan the tab opens on: the most recently touched one that isn't archived (made if there is none)."""
    row = db.execute("SELECT * FROM plans WHERE mode = ? AND archived = 0 ORDER BY updated_at DESC, id DESC LIMIT 1", (mode,)).fetchone()
    return _plan(row) or get(db, create(db, mode, default_name, default_params))


def recent(db, mode: str, limit: int = 8) -> list[dict]:
    rows = db.execute("SELECT * FROM plans WHERE mode = ? AND archived = 0 ORDER BY updated_at DESC, id DESC LIMIT ?", (mode, limit))
    return [_plan(r) for r in rows]


def touch(db, plan_id: int):
    db.execute("UPDATE plans SET updated_at = ? WHERE id = ?", (now(), plan_id))
    db.commit()


def set_params(db, plan_id: int, params: dict):
    db.execute("UPDATE plans SET params = ?, updated_at = ? WHERE id = ?", (json.dumps(params), now(), plan_id))
    db.commit()


def rename(db, plan_id: int, name: str):
    db.execute("UPDATE plans SET name = ?, updated_at = ? WHERE id = ?", (name.strip()[:80] or "Untitled", now(), plan_id))
    db.commit()


def archive(db, plan_id: int):
    """Put a plan away. Its artwork files and print history stay."""
    db.execute("UPDATE plans SET archived = 1 WHERE id = ?", (plan_id,))
    db.commit()


def bump_progress(db, plan_id: int, side: str, n: int = 1):
    """Count sheets printed per side, so a plan reopened tomorrow still knows the front is done."""
    p = get(db, plan_id)
    if not p:
        return
    p["progress"][side] = p["progress"].get(side, 0) + n
    db.execute("UPDATE plans SET progress = ?, updated_at = ? WHERE id = ?", (json.dumps(p["progress"]), now(), plan_id))
    db.commit()


def reset_progress(db, plan_id: int):
    db.execute("UPDATE plans SET progress = '{}', updated_at = ? WHERE id = ?", (now(), plan_id))
    db.commit()


# ── artwork ───────────────────────────────────────────────────────────────────
def designs(db, plan_id: int) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM plan_designs WHERE plan_id = ? ORDER BY ord, id", (plan_id,))]


def get_design(db, design_id: int, plan_id: int | None = None) -> dict | None:
    row = db.execute("SELECT * FROM plan_designs WHERE id = ?", (design_id,)).fetchone()
    return dict(row) if row and (plan_id is None or row["plan_id"] == plan_id) else None


def add_design(db, plan_id: int, name: str, front: dict, back: dict | None = None, copies: int = 0) -> int:
    """front/back are {"sha", "path", "index", "name"}: where the file is kept, which page of it, what it was called."""
    n = db.execute("SELECT COALESCE(MAX(ord), -1) + 1 FROM plan_designs WHERE plan_id = ?", (plan_id,)).fetchone()[0]
    b = back or {}
    cur = db.execute(
        "INSERT INTO plan_designs (plan_id, ord, name, front_sha, front_path, front_index, front_name, "
        "back_sha, back_path, back_index, back_name, copies) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (plan_id, n, name[:80], front["sha"], str(front["path"]), front["index"], front["name"],
         b.get("sha"), str(b["path"]) if b else None, b.get("index"), b.get("name"), copies))
    db.commit()
    touch(db, plan_id)
    return cur.lastrowid


def set_copies(db, design_id: int, copies: int):
    db.execute("UPDATE plan_designs SET copies = ? WHERE id = ?", (max(0, copies), design_id))
    db.commit()


def set_back(db, design_id: int, back: dict | None):
    b = back or {}
    db.execute("UPDATE plan_designs SET back_sha = ?, back_path = ?, back_index = ?, back_name = ? WHERE id = ?",
               (b.get("sha"), str(b["path"]) if b else None, b.get("index"), b.get("name"), design_id))
    db.commit()


def swap_sides(db, design_id: int) -> bool:
    """Front becomes back and the other way round (the files were added the wrong way up). Needs both."""
    d = get_design(db, design_id)
    if not d or not d["back_path"]:
        return False
    db.execute("UPDATE plan_designs SET front_sha = ?, front_path = ?, front_index = ?, front_name = ?, "
               "back_sha = ?, back_path = ?, back_index = ?, back_name = ? WHERE id = ?",
               (d["back_sha"], d["back_path"], d["back_index"], d["back_name"],
                d["front_sha"], d["front_path"], d["front_index"], d["front_name"], design_id))
    db.commit()
    return True


def remove_design(db, design_id: int):
    db.execute("DELETE FROM plan_designs WHERE id = ?", (design_id,))
    db.commit()


def token(plan: dict, designs_: list[dict], extra=None) -> str:
    """Identifies exactly what a print would produce, so a stale tab can't print something else."""
    blob = json.dumps([plan["id"], plan["params"], plan["progress"], [(d["id"], d["copies"], d["front_sha"], d["front_index"],
                       d["back_sha"], d["back_index"]) for d in designs_], extra], sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:10]


# ── templates ─────────────────────────────────────────────────────────────────
def save_template(db, name: str, mode: str, kind: str, payload: dict) -> int:
    assert kind in ("full", "positions")
    cur = db.execute("INSERT INTO templates (name, mode, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                     (name.strip()[:80] or "Untitled", mode, kind, json.dumps(payload), now()))
    db.commit()
    return cur.lastrowid


def templates(db, mode: str) -> list[dict]:
    rows = db.execute("SELECT * FROM templates WHERE mode = ? ORDER BY id DESC", (mode,))
    return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]


def get_template(db, template_id: int) -> dict | None:
    r = db.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
    return {**dict(r), "payload": json.loads(r["payload"])} if r else None


def delete_template(db, template_id: int):
    db.execute("DELETE FROM templates WHERE id = ?", (template_id,))
    db.commit()
