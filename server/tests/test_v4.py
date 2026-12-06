"""v4: any hospital, automatic network holds, dashboard, profile and donor self-registration."""

import datetime as dt
import os
import tempfile
import unittest

from app import config, db, engine, seed
from app.confirmation import spoken_challenge

S1, S2 = "user-1", "user-2"


def deadline(hours=8):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).isoformat(timespec="minutes")


class V4(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.DB_PATH = os.path.join(self.tmp.name, "v4.db")
        config.AUTO_VERIFY = True
        config.AUTO_HOLD = True
        config.SEED_NETWORK = True
        seed.reset()
        engine.ensure_session(S1)
        engine.ensure_session(S2)

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, sid=S1, group="O+", units=2, hospital="Apollo Hospitals, Jubilee Hills"):
        r = engine.create_blood_request(sid, 40, group, "PRBC", units, hospital, "surgery", deadline())
        self.assertEqual(r["status"], "ok", r)
        return r

    def approve(self, sid, aid):
        with db.read() as con:
            a = con.execute("SELECT kind, challenge_code FROM action_proposals WHERE id=?", (aid,)).fetchone()
        self.assertEqual(engine.record_confirmation(aid, sid, spoken_challenge(a["kind"], a["challenge_code"]))["status"],
                         "confirmed")
        return engine.execute_confirmed_action(sid, aid)

    def status(self, unit):
        with db.read() as con:
            return con.execute("SELECT status FROM inventory_units WHERE id=?", (unit,)).fetchone()[0]

    def test_any_hospital_is_accepted(self):
        r = self.create(hospital="Sunshine Multi-speciality Hospital, Madhapur")
        d = engine.request_detail(S1, r["rid"])
        self.assertEqual(d["hospital"], "Sunshine Multi-speciality Hospital, Madhapur")
        self.assertFalse(d["hospital_in_network"])
        self.assertEqual(self.create(hospital="Kondapur")["status"], "ok")          # partner hospital by area

    def test_auto_hold_blocks_stock_network_wide(self):
        r = self.create(units=2)
        held = r["network_hold"]["units"]
        self.assertEqual(len(held), 2)
        self.assertTrue(r["challenge_phrase"].startswith("confirm reserve "))
        for u in held:
            self.assertEqual(self.status(u), "held")
        # another family's search can no longer see those units
        r2 = engine.create_blood_request(S2, 30, "O+", "PRBC", 1, "Kondapur", "accident", deadline())
        self.assertFalse(set(held) & set(r2["network_hold"]["units"]))
        # holds are not coverage
        self.assertEqual(engine.get_request_status(S1, r["rid"])["outstanding"], 2)
        e = self.approve(S1, r["aid"])
        self.assertEqual((e["status"], e["outstanding"]), ("ok", 0))
        for u in held:
            self.assertEqual(self.status(u), "reserved")

    def test_decline_and_expiry_release_holds(self):
        r = self.create(units=1)
        u = r["network_hold"]["units"][0]
        engine.cancel_proposal(r["aid"], S1, "no")
        self.assertEqual(self.status(u), "available")
        r = self.create(units=1)
        u = r["network_hold"]["units"][0]
        with db.tx() as con:
            con.execute("UPDATE holds SET expires_utc=? WHERE unit_id=?", (db.iso(db.utcnow() - dt.timedelta(seconds=1)), u))
        notes = engine.expire_holds()
        self.assertTrue(notes)
        self.assertEqual(self.status(u), "available")

    def test_no_stock_means_no_hold(self):
        r = engine.create_blood_request(S1, 40, "O+", "CRYO", 2, "Kondapur", "surgery", deadline())  # no cryo stock
        self.assertEqual(r["network_hold"]["units"], [])
        self.assertNotIn("aid", r)

    def test_dashboard_detail_timeline_and_cancel(self):
        r = self.create(units=1)
        self.approve(S1, r["aid"])
        lst = engine.requests_list(S1)
        self.assertEqual(lst[0]["id"], r["rid"])
        self.assertEqual(lst[0]["state"], "fully_covered")
        d = engine.request_detail(S1, r["rid"])
        texts = [t["text"] for t in d["timeline"]]
        self.assertIn("Request created", texts)
        self.assertIn("Units allocated", texts)
        self.assertEqual(len(d["allocations"]), 1)
        self.assertEqual(engine.request_detail(S2, r["rid"])["error_code"], "ACCESS_DENIED")
        unit = d["allocations"][0]["unit_id"]
        c = engine.cancel_request(S1, r["rid"])
        self.assertEqual(c["state"], "cancelled")
        self.assertEqual(self.status(unit), "available")

    def test_profile_and_donor_registration(self):
        p = engine.set_full_profile(S1, {"name": "Rajesh Kumar", "phone": "+91-90000-00077", "language": "Telugu",
                                         "blood_group": "B+", "is_donor": True, "group_confirmed": True, "age": 30})
        self.assertTrue(p["donor_id"])
        self.assertEqual(p["language"], "Telugu")
        with db.read() as con:
            d = con.execute("SELECT * FROM donors WHERE id=?", (p["donor_id"],)).fetchone()
        self.assertEqual((d["first_name"], d["abo_rh"], d["available"]), ("Rajesh", "B+", 1))
        p = engine.set_full_profile(S1, {"is_donor": False})
        with db.read() as con:
            self.assertEqual(con.execute("SELECT available FROM donors WHERE id=?", (p["donor_id"],)).fetchone()[0], 0)

    def test_save_language_and_network_summary(self):
        self.assertEqual(engine.save_language(S1, "Hindi")["language"], "Hindi")
        self.assertEqual(engine.get_profile(S1)["language"], "Hindi")
        net = engine.network_summary()
        self.assertGreaterEqual(len(net), 10)
        self.assertTrue(any(f["available_units"] > 0 for f in net))


if __name__ == "__main__":
    unittest.main()
