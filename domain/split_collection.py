"""拆提装箱 · 移坐 · 旧家具寄售跨仓取货召回。

Cabinets too wide for the depot gate leave in pieces: the clerk records a
split collection, the system deals every removed door into the depot boxes
(glass doors ride in the one padded box), and the gate releases a set only
when every door of the cabinet is still packed.
"""
from datetime import date
from hashlib import sha256

from domain.consignment_recall import active_reservation, eligibility
from domain.contract import require_bool, require_int, require_text
from runtime.errors import BusinessError

DOOR_KINDS = ("glass", "wood")
BOX_CAPACITY = 2


def require_list(body, name, lower, upper):
    value = body.get(name)
    if not isinstance(value, list) or not lower <= len(value) <= upper:
        raise BusinessError(f"{name} expects a list of {lower} to {upper} entries", 400, code="invalid_field")
    if any(not isinstance(entry, dict) for entry in value):
        raise BusinessError(f"{name} entries must be objects", 400, code="invalid_field")
    return value


def box_plan(body):
    items = require_list(body, "items", 1, 8)
    boxes = require_list(body, "boxes", 1, 8)
    if len(items) != len(boxes):
        raise BusinessError("Each cabinet needs exactly one two-door box", code="box_plan")
    plan = [
        {"ref": require_text(entry, "ref", limit=80), "padded": require_bool(entry, "padded")}
        for entry in boxes
    ]
    if sum(entry["padded"] for entry in plan) != 1:
        raise BusinessError("Exactly one box carries padding", code="box_plan")
    if len({entry["ref"] for entry in plan}) != len(plan):
        raise BusinessError("Box references must be unique", code="box_plan")
    return items, plan


def box_view(conn, reference):
    box = conn.execute("SELECT * FROM collection_boxes WHERE box=?", (reference,)).fetchone()
    if box is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    doors = conn.execute(
        "SELECT door,lot,kind,status FROM collection_doors WHERE box=? ORDER BY door", (reference,),
    ).fetchall()
    return {
        "box": reference,
        "batch": box["batch"],
        "padded": bool(box["padded"]),
        "opened": bool(box["opened"]),
        "doors": [dict(door) for door in doors],
    }


def batch_view(conn, batch, permits):
    boxes = []
    for box in conn.execute(
        "SELECT * FROM collection_boxes WHERE batch=? ORDER BY padded DESC, box", (batch,),
    ).fetchall():
        doors = conn.execute(
            "SELECT door,lot,kind FROM collection_doors WHERE box=? ORDER BY door", (box["box"],),
        ).fetchall()
        boxes.append({"box": box["box"], "padded": bool(box["padded"]), "doors": [dict(door) for door in doors]})
    return {
        "status": "reserved",
        "batch": batch,
        "permits": [{"lot": lot, "permit": permits[lot]} for lot in sorted(permits)],
        "boxes": boxes,
    }


def reserve_split(conn, body, role):
    buyer = require_text(body, "buyer", limit=80)
    try:
        day = date.fromisoformat(require_text(body, "day", limit=10))
    except ValueError:
        raise BusinessError("Enter a collection calendar day", 400, code="invalid_collect_day") from None
    width = require_int(body, "vehicle_width_cm", 1, 800)
    items, boxes = box_plan(body)
    found_items = []
    lots_seen = set()
    for entry in items:
        checkout = require_text(entry, "handoff", limit=80)
        seen = require_int(entry, "lot_revision", 1, 1_000_000_000)
        body_cm = require_int(entry, "body_cm", 1, 800)
        door_cm = require_int(entry, "door_cm", 1, 800)
        found = eligibility(conn, checkout, day)
        if found is None or found.lot["revision"] != seen:
            raise BusinessError("Recall view no longer satisfies pickup requirements", code="stale_fulfillment")
        if found.lot["category"] != "cabinet":
            raise BusinessError("Only cabinets take removable doors", code="domain_rejection")
        gate = found.depot["gate_cm"]
        if body_cm > gate or door_cm > gate or body_cm > width or door_cm > width:
            raise BusinessError("Disassembled pieces exceed the depot gate or vehicle", code="pieces_exceed_gate")
        if found.lot["ref"] in lots_seen:
            raise BusinessError("Each cabinet appears once in a split collection", code="domain_rejection")
        lots_seen.add(found.lot["ref"])
        found_items.append((found, checkout, seen))
    batch = sha256(f"split\0{buyer}\0{day.isoformat()}\0{','.join(sorted(lots_seen))}".encode()).hexdigest()[:24]
    permits = {}
    replayed = 0
    for found, checkout, seen in found_items:
        lot = found.lot["ref"]
        prior = active_reservation(conn, lot)
        if prior is None:
            continue
        if prior["kind"] == "split" and (
            (prior["holder"], prior["day"], prior["handoff"], prior["lot_revision"])
            == (buyer, day.isoformat(), checkout, seen)
        ):
            permits[lot] = prior["permit"]
            replayed += 1
        else:
            raise BusinessError("Another buyer has reserved this pickup", code="reserved")
    if replayed == len(found_items):
        return batch_view(conn, batch, permits)
    if replayed:
        raise BusinessError("A cabinet in this plan is already reserved", code="reserved")
    for slot_ref in {found.slot["ref"] for found, _, _ in found_items}:
        slot = next(found.slot for found, _, _ in found_items if found.slot["ref"] == slot_ref)
        taken = conn.execute(
            "SELECT count(*) FROM collection_permits WHERE day=? AND calendar=? AND canceled=0",
            (day.isoformat(), slot_ref),
        ).fetchone()[0]
        needed = sum(1 for found, _, _ in found_items if found.slot["ref"] == slot_ref)
        if taken + needed > slot["slots"]:
            raise BusinessError("No staffed collection slot remains", code="pickup_capacity")
    by_lot = {found.lot["ref"]: (found, checkout, seen) for found, checkout, seen in found_items}
    for lot in sorted(lots_seen):
        found, checkout, seen = by_lot[lot]
        permit = sha256(f"{checkout}\0{buyer}\0{seen}\0{day}\0split".encode()).hexdigest()[:24]
        permits[lot] = permit
        conn.execute(
            "INSERT INTO collection_permits(permit,lot,holder,day,handoff,lot_revision,calendar,canceled,kind,batch) VALUES(?,?,?,?,?,?,?,0,?,?)",
            (permit, lot, buyer, day.isoformat(), checkout, seen, found.slot["ref"], "split", batch),
        )
    ordered_boxes = sorted(boxes, key=lambda entry: (0 if entry["padded"] else 1, entry["ref"]))
    for entry in ordered_boxes:
        conn.execute("INSERT INTO collection_boxes(box,batch,padded) VALUES(?,?,?)", (entry["ref"], batch, entry["padded"]))
    doors = [(lot, kind) for kind in DOOR_KINDS for lot in sorted(lots_seen)]
    for index, (lot, kind) in enumerate(doors):
        box = ordered_boxes[index // BOX_CAPACITY]["ref"]
        conn.execute(
            "INSERT INTO collection_doors(door,batch,box,lot,kind) VALUES(?,?,?,?,?)",
            (f"{batch}:{lot}:{kind}", batch, box, lot, kind),
        )
    return batch_view(conn, batch, permits)


def inspect_box(conn, body, role):
    return box_view(conn, require_text(body, "box", limit=80))


def open_box(conn, body, role):
    reference = require_text(body, "box", limit=80)
    retain = body.get("retain", [])
    if not isinstance(retain, list) or len(retain) > 8 or any(not isinstance(item, str) for item in retain):
        raise BusinessError("retain expects a list of door references", 400, code="invalid_field")
    box_view(conn, reference)
    conn.execute("UPDATE collection_boxes SET opened=1 WHERE box=?", (reference,))
    for door_ref in retain:
        door = conn.execute(
            "SELECT * FROM collection_doors WHERE door=? AND box=?", (door_ref, reference),
        ).fetchone()
        if door is None:
            raise BusinessError("Door is not packed in this box", 404, code="not_found")
        if door["status"] == "delivered":
            raise BusinessError("A delivered door cannot return to the depot", code="door_state")
        conn.execute(
            "UPDATE collection_doors SET status='retained', updated_at=CURRENT_TIMESTAMP WHERE door=?",
            (door_ref,),
        )
    return box_view(conn, reference)


def receipt(prior, doors):
    return {
        "status": "released",
        "lot": prior["lot"],
        "day": prior["day"],
        "doors": [
            {"door": door["door"], "box": door["box"], "kind": door["kind"], "status": door["status"]}
            for door in doors
        ],
    }


def release(conn, body, role):
    reference = require_text(body, "permit", limit=24)
    prior = conn.execute("SELECT * FROM collection_permits WHERE permit=?", (reference,)).fetchone()
    if prior is None:
        raise BusinessError("Permit is missing or revoked", code="permit_invalid")
    if prior["kind"] != "split":
        raise BusinessError("Only split collections leave in boxes", code="not_split")
    doors = conn.execute(
        "SELECT * FROM collection_doors WHERE lot=? AND batch=? ORDER BY door",
        (prior["lot"], prior["batch"]),
    ).fetchall()
    if not doors:
        raise BusinessError("No packed doors are recorded for this lot", code="doors_incomplete")
    if all(door["status"] == "delivered" for door in doors):
        return receipt(prior, doors)
    if prior["canceled"]:
        raise BusinessError("Permit is missing or revoked", code="permit_invalid")
    item = eligibility(conn, prior["handoff"], date.fromisoformat(prior["day"]))
    if item is None or item.lot["revision"] != prior["lot_revision"]:
        raise BusinessError("Recall view no longer satisfies pickup requirements", code="stale_fulfillment")
    if any(door["status"] != "packed" for door in doors):
        raise BusinessError("A retained door keeps the whole set in the depot", code="doors_incomplete")
    conn.execute(
        "UPDATE collection_doors SET status='delivered', updated_at=CURRENT_TIMESTAMP WHERE lot=? AND batch=?",
        (prior["lot"], prior["batch"]),
    )
    doors = conn.execute(
        "SELECT * FROM collection_doors WHERE lot=? AND batch=? ORDER BY door",
        (prior["lot"], prior["batch"]),
    ).fetchall()
    return receipt(prior, doors)
