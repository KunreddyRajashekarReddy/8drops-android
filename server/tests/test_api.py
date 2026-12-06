"""HTTP API tests (no Google calls). Run:  python -m unittest -v"""

import datetime as dt
import os
import tempfile
import unittest

from app import config

try:
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi test client not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.SEED_NETWORK = False
        config.DB_PATH = os.path.join(self.tmp.name, "api.db")
        config.AUTO_VERIFY = False
        import main
        self.client_cm = TestClient(main.app)
        self.c = self.client_cm.__enter__()
        self.h = {"x-demo-token": config.DEMO_TOKEN, "x-session-id": "api-user"}

    def tearDown(self):
        self.client_cm.__exit__(None, None, None)
        self.tmp.cleanup()

    def tool(self, name, **args):
        r = self.c.post("/tool", json={"name": name, "args": args}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_token_required(self):
        self.assertEqual(self.c.post("/tool", json={"name": "get_request_status", "args": {"rid": "x"}}).status_code, 401)

    def test_end_to_end_reservation_with_text_confirmation(self):
        dl = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).isoformat(timespec="minutes")
        r = self.tool("create_blood_request", age=34, group="B negative", component="red cells", units=4,
                      hospital="H-03", reason="planned surgery", deadline=dl)
        rid = r["rid"]
        self.assertEqual(self.c.post(f"/demo/verify/{rid}", headers=self.h).json()["status"], "ok")
        p = self.tool("prepare_reservation", rid=rid, ids=["U-B01-001"])
        self.assertEqual(self.tool("execute_confirmed_action", aid=p["aid"])["error_code"], "NOT_CONFIRMED")
        bad = self.c.post(f"/confirm/{p['aid']}/text", json={"text": "yes"}, headers=self.h).json()
        self.assertEqual(bad["reason"], "REJECT_CASUAL_YES")
        good = self.c.post(f"/confirm/{p['aid']}/text", json={"text": p["challenge_phrase"]}, headers=self.h).json()
        self.assertEqual(good["status"], "confirmed")
        e = self.tool("execute_confirmed_action", aid=p["aid"])
        self.assertEqual((e["status"], e["outstanding"]), ("ok", 3))
        ext = self.c.post(f"/demo/external/{rid}?ref=EXT1&units=1", headers=self.h).json()
        self.c.post(f"/demo/external-verify/{ext['ext_id']}", headers=self.h)
        st = self.c.get("/state", headers=self.h).json()
        self.assertEqual(st["requests"][0]["outstanding"], 2)

    def test_toolspec_lists_eight_tools(self):
        names = [t["name"] for t in self.c.get("/toolspec").json()]
        self.assertEqual(len(names), 10)
        self.assertNotIn("confirm_action", names)


if __name__ == "__main__":
    unittest.main()
