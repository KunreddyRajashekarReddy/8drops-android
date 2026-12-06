"""v3 features: auto-verification, short natural confirmation, donor replies and direct connect."""

import asyncio
import datetime as dt
import os
import tempfile
import types as pytypes
import unittest

from app import config, db, engine, seed, tools
from app.confirmation import spoken_challenge, validate_transcript

S1 = "fam-1"


def deadline(hours=8):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).isoformat(timespec="minutes")


class V3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.SEED_NETWORK = False
        config.DB_PATH = os.path.join(self.tmp.name, "v3.db")
        config.AUTO_VERIFY = True
        seed.reset()
        engine.ensure_session(S1)

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, units=2):
        r = engine.create_blood_request(S1, 34, "B-", "PRBC", units, "H-03", "planned surgery", deadline())
        self.assertEqual(r["status"], "ok", r)
        return r

    def code(self, aid):
        with db.read() as con:
            a = con.execute("SELECT kind, challenge_code FROM action_proposals WHERE id=?", (aid,)).fetchone()
        return a["kind"], a["challenge_code"]

    def invite(self, rid, n=2):
        ids = [d["donor_id"] for d in engine.find_eligible_donors(S1, rid, 30)["candidates"]][:n]
        p = engine.prepare_donor_outreach(S1, rid, ids)
        kind, code = self.code(p["aid"])
        self.assertTrue(p["challenge_phrase"].startswith("confirm donors "))
        self.assertEqual(engine.record_confirmation(p["aid"], S1, spoken_challenge(kind, code))["status"], "confirmed")
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["status"], "ok")
        with db.read() as con:
            return [r[0] for r in con.execute("SELECT id FROM appointments WHERE request_id=? ORDER BY donor_id",
                                              (rid,))]

    # ------------------------------------------------------------------
    def test_auto_verified_request_can_reserve_immediately(self):
        r = self.request()
        self.assertEqual(r["state"], "active")
        p = engine.prepare_reservation(S1, r["rid"], ["U-B01-001"])
        self.assertEqual(p["status"], "ok")
        kind, code = self.code(p["aid"])
        self.assertEqual(len(code), config.CODE_DIGITS)
        self.assertIn("say:", p["readback"])

    def test_short_codes_and_donor_word(self):
        self.assertEqual(validate_transcript("confirm donors four seven", "outreach", "47"), "ACCEPT")
        self.assertEqual(validate_transcript("confirm donor 47", "outreach", "47"), "ACCEPT")
        self.assertEqual(validate_transcript("confirm reserve four seven", "outreach", "47"), "REJECT_WRONG_ACTION")
        self.assertEqual(validate_transcript("confirm donors four", "outreach", "47"), "REJECT_WRONG_CODE")

    def test_inline_confirmation_flow(self):
        import main
        r = self.request(units=1)
        p = engine.prepare_reservation(S1, r["rid"], ["U-B01-001"])
        kind, code = self.code(p["aid"])
        events = []

        async def emit(m):
            events.append(m)

        async def run():
            cs = {"pending": p["aid"], "armed": False}
            await main.handle_user_utterance(S1, cs, spoken_challenge(kind, code), emit)   # not armed: ignored
            self.assertFalse(events)
            cs["armed"] = True
            await main.handle_user_utterance(S1, cs, "haan ok", emit)                      # casual yes: no action
            self.assertFalse(events)
            wrong = "confirm reserve two two" if code != "22" else "confirm reserve three three"
            await main.handle_user_utterance(S1, cs, wrong, emit)
            self.assertEqual(events[-1]["status"], "rejected")
            await main.handle_user_utterance(S1, cs, spoken_challenge(kind, code), emit)
            self.assertEqual(events[-1]["status"], "confirmed")
            self.assertIsNone(cs["pending"])
        asyncio.run(run())
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["status"], "ok")

    def test_inline_negation_cancels(self):
        import main
        r = self.request(units=1)
        p = engine.prepare_reservation(S1, r["rid"], ["U-B01-001"])
        events = []

        async def emit(m):
            events.append(m)
        asyncio.run(main.handle_user_utterance(S1, {"pending": p["aid"], "armed": True}, "nahi, abhi mat karo", emit))
        self.assertEqual(events[-1]["status"], "cancelled")
        self.assertEqual(engine.execute_confirmed_action(S1, p["aid"])["error_code"], "NOT_CONFIRMED")

    def test_direct_connect_needs_both_consents(self):
        r = self.request(units=2)
        rid = r["rid"]
        a1, a2 = self.invite(rid)
        res = engine.donor_reply(a1, True, True)
        self.assertEqual((res["state"], res["connected"]), ("accepted", False))     # requester not asked yet
        self.assertIn("set_contact_sharing", res["notify_text"])
        c = engine.set_contact_sharing(S1, rid, True)
        self.assertEqual(len(c["connected_now"]), 1)
        snap = engine.snapshot(S1)["requests"][0]
        self.assertEqual(len(snap["connections"]), 1)
        self.assertTrue(snap["connections"][0]["donor_phone"].startswith("+91-90000-1"))
        self.assertEqual(snap["outstanding"], 2)                                      # donors are not units
        donor = snap["connections"][0]["donor_id"]
        dv = engine.donor_view(donor)
        self.assertEqual(dv["contacts"][0]["requester_phone"], "+91-90000-00001")
        # second donor agrees to donate but not to share: no connection
        res2 = engine.donor_reply(a2, True, False)
        self.assertFalse(res2["connected"])
        self.assertEqual(len(engine.snapshot(S1)["requests"][0]["connections"]), 1)

    def test_decline_and_late_acceptance(self):
        r = self.request(units=1)
        a1, a2 = self.invite(r["rid"])
        self.assertEqual(engine.donor_reply(a1, False, False)["state"], "cancelled")
        p = engine.prepare_reservation(S1, r["rid"], ["U-B01-001"])
        kind, code = self.code(p["aid"])
        engine.record_confirmation(p["aid"], S1, spoken_challenge(kind, code))
        engine.execute_confirmed_action(S1, p["aid"])                     # now fully covered
        res = engine.donor_reply(a2, True, True)
        self.assertEqual(res["status"], "error")                          # invitation already cancelled at coverage

    def test_donor_call_tool_uses_appointment_from_call(self):
        r = self.request(units=2)
        engine.set_contact_sharing(S1, r["rid"], True)
        a1, _ = self.invite(r["rid"])
        sent = []
        engine.NOTIFY_HOOK = lambda s, t: sent.append((s, t))
        try:
            ctx = pytypes.SimpleNamespace(state={"appointment_id": a1})
            out = tools.record_donor_reply(True, True, ctx)
        finally:
            engine.NOTIFY_HOOK = None
        self.assertEqual(out["status"], "ok")
        self.assertEqual(sent[0][0], S1)
        self.assertIn("agreed", sent[0][1])

    def test_contact_sharing_access_isolation(self):
        r = self.request()
        engine.ensure_session("other")
        self.assertEqual(engine.set_contact_sharing("other", r["rid"], True)["error_code"], "ACCESS_DENIED")


if __name__ == "__main__":
    unittest.main()
