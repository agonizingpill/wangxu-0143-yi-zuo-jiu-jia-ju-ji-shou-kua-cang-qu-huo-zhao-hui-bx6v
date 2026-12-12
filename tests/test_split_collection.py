"""仓门宽度、整提推荐性能与拆提装箱场景 · 移坐 · 旧家具寄售跨仓取货召回。"""
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import agreements, calendar_slots, consignment_recall, depots, lots, pickups, split_collection
from runtime.errors import BusinessError
from runtime.storage import transaction

DAY = "2026-12-17"  # Thursday, matching the weekday-4 pickup window
GATE = 100
VEHICLE = 125


class ShiwanCase(unittest.TestCase):
    """石湾仓: gate 100cm, lift station and vehicle doors 125cm, thirteen cabinets."""

    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.conn = self.enterContext(transaction(Path(self.directory) / "test.sqlite3"))
        depots.apply(self.conn, {"ref": "depot-shiwan", "branch": "石湾仓", "street_km": 12, "gate_cm": GATE}, "operator")
        agreements.apply(self.conn, {"ref": "permit-shiwan", "client": "石桥旧屋", "minimum_price": 100,
                                     "sale_allowed": True, "depots": "depot-shiwan"}, "operator")
        calendar_slots.apply(self.conn, {"ref": "r-thurs", "weekday": 4, "opening": 600, "finish": 840,
                                         "slots": 8, "depots": "depot-shiwan"}, "operator")
        self.cabinets = ["cab-100", "甲", "乙"] + [f"cab-110-{n:02d}" for n in range(3, 13)]
        for ref in self.cabinets:
            width = 100 if ref == "cab-100" else 110
            lots.apply(self.conn, {"ref": ref, "category": "cabinet", "material": "oak", "length_cm": width,
                                   "depth_cm": 160, "ask": 150, "agreements": "permit-shiwan"}, "operator")
            pickups.apply(self.conn, {"ref": f"lift-{ref}", "team": "石湾两人组", "safe_cm": 125,
                                      "max_weight_kg": 80, "lots": ref, "calendar_slots": "r-thurs"}, "operator")

    def query(self):
        return consignment_recall.query(
            self.conn, {"query": "oak cabinet", "day": DAY, "vehicle_width_cm": VEHICLE}, "viewer")

    def reserve_split(self):
        return split_collection.reserve_split(self.conn, {
            "buyer": "hotel-1",
            "day": DAY,
            "vehicle_width_cm": VEHICLE,
            "items": [
                {"handoff": "lift-甲", "lot_revision": 1, "body_cm": 92, "door_cm": 46},
                {"handoff": "lift-乙", "lot_revision": 1, "body_cm": 92, "door_cm": 46},
            ],
            "boxes": [
                {"ref": "box-1", "padded": True},
                {"ref": "box-2", "padded": False},
            ],
        }, "operator")

    def permits_by_lot(self, reserved):
        return {entry["lot"]: entry["permit"] for entry in reserved["permits"]}

    def box_doors(self, box):
        return split_collection.inspect_box(self.conn, {"box": box}, "viewer")["doors"]


class WholePickupGateTests(ShiwanCase):
    def test_recommendation_lists_only_the_gate_fitting_cabinet(self):
        result = self.query()
        self.assertEqual(result["status"], "available")
        self.assertEqual([entry["lot"] for entry in result["lots"]], ["cab-100"])
        self.assertEqual(result["lots"][0]["required_width"], 100)

    def test_only_gate_fitting_cabinet_gets_a_whole_permit(self):
        permit = consignment_recall.reserve(self.conn, {"handoff": "lift-cab-100", "day": DAY, "buyer": "hotel-1",
                                                        "vehicle_width_cm": VEHICLE, "lot_revision": 1}, "operator")
        self.assertEqual(consignment_recall.verify(self.conn, {"permit": permit["permit"]}, "viewer")["status"],
                         "collectable")
        for ref in self.cabinets[1:]:
            with self.assertRaises(BusinessError) as failure:
                consignment_recall.reserve(self.conn, {"handoff": f"lift-{ref}", "day": DAY, "buyer": "hotel-1",
                                                       "vehicle_width_cm": VEHICLE, "lot_revision": 1}, "operator")
            self.assertEqual(failure.exception.code, "stale_fulfillment", ref)

    def test_whole_permit_over_the_gate_no_longer_verifies(self):
        self.conn.execute(
            "INSERT INTO collection_permits(permit,lot,holder,day,handoff,lot_revision,calendar,canceled,kind)"
            " VALUES(?,?,?,?,?,?,?,0,'whole')",
            ("x" * 24, "甲", "hotel-1", DAY, "lift-甲", 1, "r-thurs"))
        self.assertEqual(consignment_recall.verify(self.conn, {"permit": "x" * 24}, "viewer"),
                         {"status": "invalid", "reason": "exceeds_depot_gate"})

    def test_recommendation_stays_fast_with_thirteen_unreserved_cabinets(self):
        self.assertEqual(self.query()["lots"][0]["lot"], "cab-100")  # warm up
        slow = 0
        for _ in range(50):
            start = time.perf_counter()
            result = self.query()
            if time.perf_counter() - start > 0.006:
                slow += 1
        self.assertEqual([entry["lot"] for entry in result["lots"]], ["cab-100"])
        self.assertLessEqual(slow, 2, f"{slow} of 50 queries exceeded 6ms")


class SplitReservationTests(ShiwanCase):
    def test_split_reservation_packs_four_doors_without_gap_or_overlap(self):
        reserved = self.reserve_split()
        self.assertEqual(reserved["status"], "reserved")
        self.assertEqual({entry["lot"] for entry in reserved["permits"]}, {"甲", "乙"})
        seen = []
        for box in ("box-1", "box-2"):
            doors = self.box_doors(box)
            self.assertEqual(len(doors), 2, box)
            seen.extend((door["lot"], door["kind"]) for door in doors)
        self.assertEqual(sorted(seen), sorted([("甲", "glass"), ("甲", "wood"), ("乙", "glass"), ("乙", "wood")]))

    def test_glass_doors_ride_in_the_padded_box(self):
        self.reserve_split()
        padded = split_collection.inspect_box(self.conn, {"box": "box-1"}, "viewer")
        self.assertTrue(padded["padded"])
        self.assertEqual({door["kind"] for door in padded["doors"]}, {"glass"})
        self.assertEqual({door["lot"] for door in padded["doors"]}, {"甲", "乙"})
        plain = split_collection.inspect_box(self.conn, {"box": "box-2"}, "viewer")
        self.assertEqual({door["kind"] for door in plain["doors"]}, {"wood"})

    def test_split_reservation_replays_for_same_buyer_and_blocks_others(self):
        reserved = self.reserve_split()
        again = self.reserve_split()
        self.assertEqual(again, reserved)
        body = {"buyer": "hotel-2", "day": DAY, "vehicle_width_cm": VEHICLE,
                "items": [{"handoff": "lift-甲", "lot_revision": 1, "body_cm": 92, "door_cm": 46}],
                "boxes": [{"ref": "box-3", "padded": True}]}
        with self.assertRaises(BusinessError) as failure:
            split_collection.reserve_split(self.conn, body, "operator")
        self.assertEqual(failure.exception.code, "reserved")

    def test_split_permit_verifies_despite_the_gate(self):
        reserved = self.reserve_split()
        for permit in self.permits_by_lot(reserved).values():
            self.assertEqual(consignment_recall.verify(self.conn, {"permit": permit}, "viewer")["status"],
                             "collectable")

    def test_pieces_must_still_fit_the_gate(self):
        body = {"buyer": "hotel-1", "day": DAY, "vehicle_width_cm": VEHICLE,
                "items": [{"handoff": "lift-甲", "lot_revision": 1, "body_cm": 104, "door_cm": 46}],
                "boxes": [{"ref": "box-1", "padded": True}]}
        with self.assertRaises(BusinessError) as failure:
            split_collection.reserve_split(self.conn, body, "operator")
        self.assertEqual(failure.exception.code, "pieces_exceed_gate")

    def test_box_plan_requires_one_padded_box_per_cabinet(self):
        base = {"buyer": "hotel-1", "day": DAY, "vehicle_width_cm": VEHICLE,
                "items": [{"handoff": "lift-甲", "lot_revision": 1, "body_cm": 92, "door_cm": 46}]}
        for boxes in ([{"ref": "box-1", "padded": False}],
                      [{"ref": "box-1", "padded": True}, {"ref": "box-2", "padded": False}]):
            with self.assertRaises(BusinessError) as failure:
                split_collection.reserve_split(self.conn, {**base, "boxes": boxes}, "operator")
            self.assertEqual(failure.exception.code, "box_plan", boxes)

    def test_unknown_box_reports_not_found(self):
        with self.assertRaises(BusinessError) as failure:
            split_collection.inspect_box(self.conn, {"box": "box-9"}, "viewer")
        self.assertEqual(failure.exception.code, "not_found")


class LateBlockAndReleaseTests(ShiwanCase):
    def test_late_block_keeps_first_cabinet_and_releases_second(self):
        permits = self.permits_by_lot(self.reserve_split())
        held = consignment_recall.block(self.conn, {"lot": "甲", "notice": "产权待核"}, "admin")
        self.assertEqual(held["revoked_permits"], 1)
        self.assertEqual(consignment_recall.verify(self.conn, {"permit": permits["甲"]}, "viewer")["status"], "invalid")
        self.assertEqual(consignment_recall.verify(self.conn, {"permit": permits["乙"]}, "viewer")["status"],
                         "collectable")
        # 仓员开箱取件: 甲的两扇门分处两箱, 逐一取出留仓
        for box in ("box-1", "box-2"):
            keep = [door["door"] for door in self.box_doors(box) if door["lot"] == "甲"]
            self.assertEqual(len(keep), 1, box)
            view = split_collection.open_box(self.conn, {"box": box, "retain": keep}, "operator")
            self.assertTrue(view["opened"])
        for box in ("box-1", "box-2"):
            for door in self.box_doors(box):
                self.assertEqual(door["status"], "retained" if door["lot"] == "甲" else "packed", door)
        with self.assertRaises(BusinessError) as failure:
            split_collection.release(self.conn, {"permit": permits["甲"]}, "operator")
        self.assertEqual(failure.exception.code, "permit_invalid")
        # 旅店凭乙的取货证提走全套
        receipt = split_collection.release(self.conn, {"permit": permits["乙"]}, "operator")
        self.assertEqual(receipt["status"], "released")
        self.assertEqual(receipt["lot"], "乙")
        self.assertEqual(len(receipt["doors"]), 2)
        self.assertEqual({door["status"] for door in receipt["doors"]}, {"delivered"})
        # 交货回执丢失后重试不重复出库
        self.assertEqual(split_collection.release(self.conn, {"permit": permits["乙"]}, "operator"), receipt)
        # 按原箱号仍能查清每扇门是留仓还是已交
        for box in ("box-1", "box-2"):
            for door in self.box_doors(box):
                self.assertEqual(door["status"], "retained" if door["lot"] == "甲" else "delivered", door)

    def test_missing_door_holds_the_whole_set(self):
        permits = self.permits_by_lot(self.reserve_split())
        target = next(door["door"] for door in self.box_doors("box-1") if door["lot"] == "乙")
        split_collection.open_box(self.conn, {"box": "box-1", "retain": [target]}, "operator")
        with self.assertRaises(BusinessError) as failure:
            split_collection.release(self.conn, {"permit": permits["乙"]}, "operator")
        self.assertEqual(failure.exception.code, "doors_incomplete")
        for box in ("box-1", "box-2"):
            for door in self.box_doors(box):
                if door["lot"] == "乙":
                    self.assertNotEqual(door["status"], "delivered", door)

    def test_delivered_door_cannot_be_pulled_back(self):
        permits = self.permits_by_lot(self.reserve_split())
        split_collection.release(self.conn, {"permit": permits["乙"]}, "operator")
        door = next(door["door"] for door in self.box_doors("box-1") if door["lot"] == "乙")
        with self.assertRaises(BusinessError) as failure:
            split_collection.open_box(self.conn, {"box": "box-1", "retain": [door]}, "operator")
        self.assertEqual(failure.exception.code, "door_state")

    def test_whole_permit_is_not_released_in_boxes(self):
        permit = consignment_recall.reserve(self.conn, {"handoff": "lift-cab-100", "day": DAY, "buyer": "hotel-1",
                                                        "vehicle_width_cm": VEHICLE, "lot_revision": 1}, "operator")
        with self.assertRaises(BusinessError) as failure:
            split_collection.release(self.conn, {"permit": permit["permit"]}, "operator")
        self.assertEqual(failure.exception.code, "not_split")


if __name__ == "__main__":
    unittest.main()
