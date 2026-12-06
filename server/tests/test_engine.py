"""Backend tests (spec section 14). Run:  python -m unittest -v
No Google Cloud access is needed: confirmations are fed as transcripts.
"""

import datetime as dt
import json
import os
import tempfile
import threading
import unittest

from app import config, db, engine, seed
from app.confirmation import CODE_WORDS, validate_transcript

S1, S2 = "sess-A", "sess-B"


def deadline(hours=8):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).isoformat(timespec="minutes")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.SEED_NETWORK = False
        config.DB_PATH = os.path.join(self.tmp.name, "test.db")
        config.AUTO_VERIFY = False   # these tests exercise the explicit staff-verification path
        seed.reset()
        engine.ensure_session(S1)
        engine.ensure_session(S2)

    def tearDown(self):
        self.tmp.cleanup()

    # helpers ---------------------------------------------------------------
    def new_request(self, units=4, sid=S1, verify=True, group="B-", hours=8):
        r = engine.create_blood_request(sid, 34, group, "PRBC", units, "H-03", "planned surgery", deadline(hours))
        self.assertEqual(r["status"], "ok", r)
        if verify:
            self.assertEqual(engine.verify_request(r["rid"])["status"], "ok")
        return r["rid"]

    def phrase(self, aid):
        with db.read() as con:
            a = con.execute("SELECT kind, challenge_code FROM action_proposals WHERE id=?", (aid,)).fetchone()
        return f"confirm {a['kind']} " + " ".join(CODE_WORDS[c] for c in a["challenge_code"])

    def confirm(self, aid, sid=S1, text=None):
        return engine.record_confirmation(aid, sid, text if text is not None else self.phrase(aid))

    def reserve(self, rid, ids, sid=S1):
        p = engine.prepare_reservation(sid, rid, ids)
        self.assertEqual(p["status"], "ok", p)
        self.assertEqual(self.confirm(p["aid"], sid)["status"], "confirmed")
        e = engine.execute_confirmed_action(sid, p["aid"])
        self.assertEqual(e["status"], "ok", e)
        return e

    def outstanding(self, rid):
        return engine.get_request_status(S1, rid)["outstanding"]


class TestValidation(Base):
    def test_clarifies_instead_of_guessing(self):
        cases = {
            "positive": "CLARIFY_ABO", "O": "CLARIFY_RH", "B": "CLARIFY_RH",
        }
        for grp, code in cases.items():
            r = engine.create_blood_request(S1, 30, grp, "PRBC", 2, "H-03", "surgery", deadline())
            self.assertEqual((r["status"], r["error_code"]), ("clarify", code), grp)
        r = engine.create_blood_request(S1, 30, "B-", "bottles", 2, "H-03", "surgery", deadline())
        self.assertEqual(r["error_code"], "CLARIFY_COMPONENT")
        r = engine.create_blood_request(S1, 30, "B-", "PRBC", 2, "H-03", "surgery", "tomorrow 8 AM")
        self.assertEqual(r["error_code"], "CLARIFY_DEADLINE")
        self.assertIn("current_local_time", r)
        r = engine.create_blood_request(S1, 30, "B-", "PRBC", 2, "Demo", "surgery", deadline())
        self.assertEqual(r["error_code"], "CLARIFY_HOSPITAL")  # more than one 'Demo' hospital

    def test_new_request_is_draft_and_cannot_be_reserved(self):
        rid = self.new_request(verify=False)
        self.assertEqual(engine.search_inventory(S1, rid)["status"], "ok")      # read-only allowed
        r = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        self.assertEqual(r["error_code"], "NOT_VERIFIED")

    def test_inventory_exceptions(self):
        rid = self.new_request(hours=8)
        inv = engine.search_inventory(S1, rid)
        self.assertEqual([u["unit_id"] for u in inv["confirmable"]], ["U-B01-001"])
        self.assertEqual([u["unit_id"] for u in inv["provisional"]], ["U-H02-003"])
        ex = inv["excluded"]
        self.assertEqual(ex.get("facility licence not valid"), 2)
        self.assertEqual(ex.get("expires before it is needed"), 1)
        self.assertEqual(ex.get("held as facility safety stock"), 1)

    def test_challenge_validator(self):
        code = "472"
        self.assertEqual(validate_transcript("confirm reserve four seven two", "reserve", code), "ACCEPT")
        self.assertEqual(validate_transcript("Confirm reserve, 4 7 2.", "reserve", code), "ACCEPT")
        self.assertEqual(validate_transcript("confirm reserve for seven two", "reserve", code), "ACCEPT")
        self.assertEqual(validate_transcript("", "reserve", code), "REJECT_SILENCE")
        self.assertEqual(validate_transcript("yes", "reserve", code), "REJECT_CASUAL_YES")
        self.assertEqual(validate_transcript("haan kar do", "reserve", code), "REJECT_CASUAL_YES")
        self.assertEqual(validate_transcript("no don't confirm reserve four seven two", "reserve", code),
                         "REJECT_NEGATION")
        self.assertEqual(validate_transcript("confirm reserve four seven three", "reserve", code), "REJECT_WRONG_CODE")
        self.assertEqual(validate_transcript("confirm reserve four seven two two", "reserve", code),
                         "REJECT_WRONG_CODE")
        self.assertEqual(validate_transcript("confirm outreach four seven two", "reserve", code), "REJECT_WRONG_ACTION")
        self.assertEqual(validate_transcript("confirm reserve", "reserve", code), "REJECT_MISSING_CODE")


class TestFourUnitScenario(Base):
    def test_spec_section_05_example(self):
        """Prescribed 4 -> reserve U1 (3) -> E1 pending (3) -> E1 verified (2) -> reserve two more (0)
        -> U1 fails crossmatch (1)."""
        rid = self.new_request(units=4)
        self.assertEqual(self.outstanding(rid), 4)
        self.reserve(rid, ["U-B01-001"])
        self.assertEqual(self.outstanding(rid), 3)
        e1 = engine.report_external(rid, "EXT1", 1)
        self.assertEqual(self.outstanding(rid), 3)                  # pending is not coverage
        self.assertEqual(engine.report_external(rid, "EXT1", 1)["ext_id"], e1["ext_id"])  # duplicate reconciled
        engine.set_external(e1["ext_id"], True)
        self.assertEqual(self.outstanding(rid), 2)
        engine.confirm_stock("U-H02-003")                          # live confirmation of stale stock
        engine.mark_tested("U-B02-005")                            # testing completed
        self.reserve(rid, ["U-H02-003", "U-B02-005"])
        st = engine.get_request_status(S1, rid)
        self.assertEqual((st["outstanding"], st["state"]), (0, "fully_covered"))
        engine.crossmatch_fail("U-B01-001")
        st = engine.get_request_status(S1, rid)
        self.assertEqual((st["outstanding"], st["state"]), (1, "reopened"))

    def test_quantity_increase_bumps_nothing_silently(self):
        rid = self.new_request(units=1)
        self.reserve(rid, ["U-B01-001"])
        self.assertEqual(engine.get_request_status(S1, rid)["state"], "fully_covered")
        r = engine.prepare_reservation(S1, rid, ["U-H02-003"])
        self.assertEqual(r["error_code"], "FULLY_COVERED")


class TestAuthorization(Base):
    def test_unconfirmed_execution_is_blocked(self):
        rid = self.new_request()
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        r = engine.execute_confirmed_action(S1, p["aid"])
        self.assertEqual(r["error_code"], "NOT_CONFIRMED")
        self.assertEqual(self.outstanding(rid), 4)
        with db.read() as con:
            self.assertEqual(con.execute("SELECT status FROM inventory_units WHERE id='U-B01-001'").fetchone()[0],
                             "available")
            ev = [x[0] for x in con.execute("SELECT event FROM audit_logs")]
        self.assertIn("execution_blocked", ev)                       # audit kept although action refused

    def test_negation_casual_yes_and_wrong_code_rejected(self):
        rid = self.new_request()
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        for text, reason in [("yes go ahead", "REJECT_CASUAL_YES"), ("no stop", "REJECT_NEGATION")]:
            self.assertEqual(self.confirm(p["aid"], text=text)["reason"], reason)
        r = self.confirm(p["aid"], text="confirm reserve two two two")
        self.assertIn(r["reason"], ("REJECT_WRONG_CODE", "ALREADY_REJECTED"))
        # three failed attempts: the proposal is closed and needs a new one
        self.assertEqual(self.confirm(p["aid"])["status"], "rejected")
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["error_code"], "NOT_CONFIRMED")

    def test_expired_challenge(self):
        rid = self.new_request()
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        with db.tx() as con:
            con.execute("UPDATE action_proposals SET expires_utc=? WHERE id=?",
                        (db.iso(db.utcnow() - dt.timedelta(seconds=1)), p["aid"]))
        self.assertEqual(self.confirm(p["aid"])["reason"], "EXPIRED")

    def test_stale_request_version(self):
        rid = self.new_request()
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        with db.tx() as con:
            con.execute("UPDATE requests SET version=version+1 WHERE id=?", (rid,))
        self.assertEqual(self.confirm(p["aid"])["reason"], "STALE_REQUEST")

    def test_duplicate_execution_is_idempotent(self):
        rid = self.new_request()
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        self.confirm(p["aid"])
        first = engine.execute_confirmed_action(S1, p["aid"])
        second = engine.execute_confirmed_action(S1, p["aid"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(first["reserved_units"], second["reserved_units"])
        self.assertEqual(self.outstanding(rid), 3)
        # replaying the confirmation audio is rejected too
        self.assertEqual(self.confirm(p["aid"])["reason"], "ALREADY_EXECUTED")

    def test_access_isolation(self):
        rid = self.new_request(sid=S1)
        self.assertEqual(engine.get_request_status(S2, rid)["error_code"], "ACCESS_DENIED")
        self.assertEqual(engine.prepare_reservation(S2, rid, ["U-B01-001"])["error_code"], "ACCESS_DENIED")
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        self.assertEqual(engine.record_confirmation(p["aid"], S2, self.phrase(p["aid"]))["reason"], "SESSION_MISMATCH")
        self.confirm(p["aid"])
        self.assertEqual(engine.execute_confirmed_action(S2, p["aid"])["error_code"], "ACCESS_DENIED")

    def test_over_coverage_and_unconfirmable_units(self):
        rid = self.new_request(units=1)
        self.assertEqual(engine.prepare_reservation(S1, rid, ["U-B01-001", "U-H02-003"])["error_code"], "OVER_COVERAGE")
        self.assertEqual(engine.prepare_reservation(S1, rid, ["U-B03-006"])["error_code"], "UNIT_NOT_CONFIRMABLE")
        self.assertEqual(engine.prepare_reservation(S1, rid, ["U-H02-003"])["error_code"], "UNIT_NOT_CONFIRMABLE")


class TestConcurrencyAndChanges(Base):
    def test_concurrent_reservations_for_the_same_unit(self):
        r1 = self.new_request(units=1, sid=S1)
        r2 = self.new_request(units=1, sid=S2)
        p1 = engine.prepare_reservation(S1, r1, ["U-B01-001"])
        p2 = engine.prepare_reservation(S2, r2, ["U-B01-001"])
        self.confirm(p1["aid"], S1)
        self.confirm(p2["aid"], S2)
        results = []
        threads = [threading.Thread(target=lambda s, a: results.append(engine.execute_confirmed_action(s, a)),
                                    args=(s, a)) for s, a in ((S1, p1["aid"]), (S2, p2["aid"]))]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(r["status"] for r in results), ["error", "ok"])
        self.assertEqual([r["error_code"] for r in results if r["status"] == "error"], ["SCOPE_CHANGED"])
        with db.read() as con:
            n = con.execute("SELECT COUNT(*) FROM reservations WHERE unit_id='U-B01-001' AND status='active'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_recall_reopens(self):
        rid = self.new_request(units=1)
        self.reserve(rid, ["U-B01-001"])
        engine.recall_unit("U-B01-001")
        st = engine.get_request_status(S1, rid)
        self.assertEqual((st["outstanding"], st["state"]), (1, "reopened"))

    def test_stock_taken_between_confirm_and_execute(self):
        rid = self.new_request(units=1)
        p = engine.prepare_reservation(S1, rid, ["U-B01-001"])
        self.confirm(p["aid"])
        engine.recall_unit("U-B01-001")
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["error_code"], "SCOPE_CHANGED")


class TestDonors(Base):
    def test_preliminary_eligibility_filters(self):
        rid = self.new_request()
        found = engine.find_eligible_donors(S1, rid, 30)
        ids = {d["donor_id"] for d in found["candidates"]}
        self.assertFalse(ids & {"D-003", "D-007", "D-008", "D-009", "D-010", "D-011"})
        self.assertTrue(ids)
        self.assertNotIn("first_name", json.dumps(found))              # minimal donor data to the agent
        self.assertEqual(engine.find_eligible_donors(S1, rid, 7)["radius_km"], 15)   # snapped to a band

    def test_outreach_needs_confirmation_and_respects_withdrawal(self):
        rid = self.new_request(units=1)
        ids = [d["donor_id"] for d in engine.find_eligible_donors(S1, rid, 30)["candidates"]][:2]
        p = engine.prepare_donor_outreach(S1, rid, ids)
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["error_code"], "NOT_CONFIRMED")
        self.confirm(p["aid"])
        engine.withdraw_consent(ids[0])                              # consent withdrawn before commit
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["error_code"], "SCOPE_CHANGED")
        p2 = engine.prepare_donor_outreach(S1, rid, ids[1:])
        self.confirm(p2["aid"])
        self.assertEqual(engine.execute_confirmed_action(S1, p2["aid"])["invited_donors"], 1)
        # donor acceptance is not coverage
        with db.read() as con:
            apt = con.execute("SELECT id FROM appointments WHERE request_id=?", (rid,)).fetchone()[0]
        engine.donor_respond(apt, "accepted")
        self.assertEqual(self.outstanding(rid), 1)

    def test_coverage_cancels_open_invitations_and_late_acceptance(self):
        rid = self.new_request(units=1)
        ids = [d["donor_id"] for d in engine.find_eligible_donors(S1, rid, 30)["candidates"]][:1]
        p = engine.prepare_donor_outreach(S1, rid, ids)
        self.confirm(p["aid"])
        engine.execute_confirmed_action(S1, p["aid"])
        self.reserve(rid, ["U-B01-001"])
        with db.read() as con:
            st = con.execute("SELECT state, note FROM appointments WHERE request_id=?", (rid,)).fetchone()
        self.assertEqual(st["state"], "cancelled")
        self.assertIn("coverage complete", st["note"])

    def test_batch_limit(self):
        rid = self.new_request()
        r = engine.prepare_donor_outreach(S1, rid, ["D-001", "D-002", "D-004", "D-005", "D-006", "D-016"])
        self.assertEqual(r["error_code"], "BATCH_TOO_LARGE")


class TestAuditAndMonitoring(Base):
    def test_audit_log_is_append_only(self):
        with self.assertRaises(Exception):
            with db.tx() as con:
                con.execute("DELETE FROM audit_logs")

    def test_escalation_near_deadline(self):
        rid = self.new_request(units=2, hours=1)
        notes = engine.monitor_tick()
        self.assertTrue(any(rid in n[1] for n in notes))
        self.assertTrue(engine.get_request_status(S1, rid)["open_escalations"])
        self.assertFalse([n for n in engine.monitor_tick() if rid in n[1]])   # only once

    def test_replan_is_read_only(self):
        rid = self.new_request()
        with db.read() as con:
            before = con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        plan = engine.replan_procurement(S1, rid)
        self.assertEqual(plan["status"], "ok")
        self.assertTrue(any("U-B01-001" in step for step in plan["plan"]))
        with db.read() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], before)


if __name__ == "__main__":
    unittest.main()
