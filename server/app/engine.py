"""Policy and transaction services (spec sections 04-07, 10-12).

Everything that changes data happens here, inside one serialised database
transaction that also writes the audit record and the outbox event. The
voice agent can only reach these functions through the eight tools in
tools.py, and it can never mint a confirmation: actions run only after the
separate confirmation service (record_confirmation) has accepted the user's
own spoken challenge.
"""

import datetime as dt
import json
import math
import secrets

from . import config, db, rules
from .confirmation import spoken_challenge, validate_transcript
from .rules import Clarify

LIVE_ALLOCATION = ("active", "in_transit", "accepted")
NOTIFY_HOOK = None   # set by main.py: callable(session_id, text) -> sends [SYSTEM] text to live calls
VERIFIED_STATES = ("active", "partially_covered", "reopened", "escalated")
OPEN_APPT_STATES = ("invited", "accepted", "scheduled", "screened", "collected")


class EngineError(Exception):
    def __init__(self, code: str, message: str, next_step: str = "", commit: bool = False):
        super().__init__(message)
        self.code, self.message, self.next_step = code, message, next_step
        self.commit = commit  # keep audit/state writes made before raising


# ------------------------------------------------------------------ results

def ok(**kw) -> dict:
    return {"status": "ok", **kw}


def as_result(fn):
    """Turn Clarify/EngineError into structured results the agent can act on."""
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except Clarify as c:
            return {"status": "clarify", "error_code": c.code, "question": c.question, **c.extra,
                    "next_step": "Ask the user this question. Do not guess the answer."}
        except EngineError as e:
            return {"status": "error", "error_code": e.code, "message": e.message, "next_step": e.next_step}
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


# ------------------------------------------------------------------ helpers

def km_between(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 1)


def travel_min(km: float) -> int:
    return max(5, int(round(km / config.TRAVEL_KMPH * 60)))


def ensure_session(session_id: str, role: str = "requester", label: str = "") -> None:
    with db.tx() as con:
        con.execute("INSERT OR IGNORE INTO sessions(id, actor_role, actor_label, created_at, contact_name, "
                    "contact_phone) VALUES (?,?,?,?,?,?)",
                    (session_id, role, label or role, db.iso(db.utcnow()), "Demo attendant", "+91-90000-00001"))


def _req(con, rid: str) -> dict:
    r = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if r is None:
        raise EngineError("UNKNOWN_REQUEST", f"No request {rid}.", "Ask the user which request they mean.")
    return dict(r)


def _authorize(con, session_id: str, req: dict) -> None:
    """Access isolation: only the session that created a request may act on it."""
    if req["session_id"] != session_id:
        db.audit(con, session_id, "access_denied", req["id"])
        raise EngineError("ACCESS_DENIED", "This session is not authorised for that request.",
                          "Tell the user you cannot access that request.", commit=True)


def _line(con, rid: str) -> dict:
    return dict(con.execute("SELECT * FROM request_line_items WHERE request_id=?", (rid,)).fetchone())


def _hospital(con, fid: str) -> dict:
    return dict(con.execute("SELECT * FROM facilities WHERE id=?", (fid,)).fetchone())


def coverage(con, line_id: str) -> dict:
    """Covered = live allocations + verified external units. Holds, donor promises and
    unverified reports are NOT coverage (spec section 05)."""
    allocated = con.execute(
        f"SELECT COUNT(*) FROM reservations WHERE line_item_id=? AND status IN {LIVE_ALLOCATION}",
        (line_id,)).fetchone()[0]
    ext_verified = con.execute(
        "SELECT COALESCE(SUM(units),0) FROM external_arrangements WHERE line_item_id=? AND status='verified'",
        (line_id,)).fetchone()[0]
    ext_pending = con.execute(
        "SELECT COALESCE(SUM(units),0) FROM external_arrangements WHERE line_item_id=? "
        "AND status='pending_verification'", (line_id,)).fetchone()[0]
    return {"allocated_units": allocated, "external_verified_units": ext_verified,
            "external_pending_units": ext_pending, "covered": allocated + ext_verified}


def outstanding(con, rid: str) -> int:
    line = _line(con, rid)
    return max(0, line["prescribed_qty"] - coverage(con, line["id"])["covered"])


def _set_state(con, req: dict, new_state: str, actor: str, why: str) -> None:
    if req["state"] == new_state:
        return
    con.execute("UPDATE requests SET state=?, updated_at=? WHERE id=?", (new_state, db.iso(db.utcnow()), req["id"]))
    db.audit(con, actor, "request_state_changed", req["id"], old=req["state"], new=new_state, why=why)
    db.outbox(con, "request.state", request_id=req["id"], state=new_state)
    req["state"] = new_state


def _recompute(con, rid: str, actor: str) -> dict:
    req = _req(con, rid)
    if req["state"] in ("draft", "verification_pending", "cancelled", "accepted_closed", "on_hold"):
        return req
    line = _line(con, rid)
    cov = coverage(con, line["id"])["covered"]
    was_full = req["state"] in ("fully_covered", "reopened")
    if cov >= line["prescribed_qty"]:
        _set_state(con, req, "fully_covered", actor, "coverage complete")
        _stop_procurement(con, rid, actor)
        if cov > line["prescribed_qty"]:
            db.audit(con, actor, "surplus_detected", rid, covered=cov, prescribed=line["prescribed_qty"],
                     action="facility reconciliation needed; nothing is discarded or redirected automatically")
    elif was_full:
        _set_state(con, req, "reopened", actor, "coverage dropped below prescription")
    elif req["state"] != "escalated":
        _set_state(con, req, "partially_covered" if cov > 0 else "active", actor, "coverage recalculated")
    return req


def _stop_procurement(con, rid: str, actor: str) -> None:
    """Coverage reached: cancel pending proposals and open invitations respectfully."""
    n = con.execute("UPDATE action_proposals SET state='cancelled' WHERE request_id=? "
                    "AND state IN ('proposed','confirmed')", (rid,)).rowcount
    m = con.execute("UPDATE appointments SET state='cancelled', note='coverage complete: donor thanked', "
                    "updated_at=? WHERE request_id=? AND state IN ('invited','accepted')",
                    (db.iso(db.utcnow()), rid)).rowcount
    _release_holds(con, rid, actor, "coverage complete")
    if n or m:
        db.audit(con, actor, "procurement_stopped", rid, proposals_cancelled=n, invitations_cancelled=m)
        db.outbox(con, "donor.invitations_cancelled", request_id=rid, count=m)


# ------------------------------------------------------------- facilities

def _resolve_hospital(con, text: str) -> dict:
    """Receiving facility must be a hospital (standalone blood centres are supply partners)."""
    hs = [dict(r) for r in con.execute("SELECT * FROM facilities WHERE kind != 'blood_centre'")]
    raw = (text or "").strip()
    t = raw.lower().replace("'", "").replace("\u2019", "")
    if len(t) < 3:
        raise Clarify("CLARIFY_HOSPITAL", "Which hospital, and which branch or area, should receive the blood?")
    for h in hs:
        if t == h["id"].lower():
            return h
    words = [w for w in t.replace(",", " ").replace("-", " ").split() if len(w) > 2 and w != "hospital"]
    matches = [h for h in hs if words and all(w in (h["name"] + " " + h["branch"]).lower().replace("'", "") for w in words)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        options = [{"id": h["id"], "name": h["name"], "branch": h["branch"]} for h in matches]
        raise Clarify("CLARIFY_HOSPITAL", "Which branch of that hospital should receive the blood?", options=options)
    # Any hospital is accepted: it is added as a destination outside the partner network.
    for h in hs:
        if not h["in_network"] and h["name"].lower() == raw.lower():
            return h
    fid = db.new_id("H-X")
    con.execute("INSERT INTO facilities(id, name, branch, kind, lat, lon, licence_valid, safety_stock_json, in_network, "
                "area) VALUES (?,?,?,?,?,?,1,'{}',0,NULL)",
                (fid, raw[:80], "", "hospital", config.CITY_LAT, config.CITY_LON))
    db.audit(con, "system", "hospital_added", None, facility_id=fid, name=raw[:80],
             note="destination outside the partner network; location approximate until confirmed")
    return dict(con.execute("SELECT * FROM facilities WHERE id=?", (fid,)).fetchone())


# ------------------------------------------------------------- tool: create

@as_result
def create_blood_request(session_id, age, group, component, units, hospital, reason, deadline) -> dict:
    """Create a DRAFT request (state verification_pending). Nothing is reserved."""
    g = rules.parse_group(group)
    comp = rules.parse_component(component)
    n = rules.parse_units(units)
    a = rules.parse_age(age)
    d = rules.parse_deadline(deadline)
    if not (reason or "").strip():
        raise Clarify("CLARIFY_REASON", "What is the blood needed for, for example surgery or an emergency?")
    with db.tx() as con:
        h = _resolve_hospital(con, hospital)
        dupes = [r["id"] for r in con.execute(
            "SELECT r.id FROM requests r JOIN request_line_items l ON l.request_id=r.id "
            "WHERE r.session_id=? AND r.hospital_id=? AND l.abo_rh=? AND l.component=? "
            "AND r.state NOT IN ('cancelled','accepted_closed')", (session_id, h["id"], g, comp))]
        rid = db.new_id("R")
        now = db.iso(db.utcnow())
        con.execute("INSERT INTO requests(id, session_id, patient_ref, age, hospital_id, reason, deadline_utc, "
                    "state, version, allow_alternatives, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, session_id, db.new_id("PT"), a, h["id"], reason.strip(), db.iso(d),
                     "verification_pending", 1, 0, now, now))
        con.execute("INSERT INTO request_line_items VALUES (?,?,?,?,?)", (db.new_id("L"), rid, comp, g, n))
        db.audit(con, session_id, "request_created", rid, group=g, component=comp, units=n, hospital=h["id"],
                 deadline=db.iso(d))
        db.outbox(con, "request.created", request_id=rid)
        state, version = "verification_pending", 1
        if config.AUTO_VERIFY:
            con.execute("UPDATE requests SET state='active', version=2 WHERE id=?", (rid,))
            db.audit(con, "system", "request_auto_verified", rid,
                     note="prototype: simulated digital requisition check; production needs hospital verification")
            state, version = "active", 2
    readback = {"blood_group": rules.spoken_group(g), "component": comp, "units": n,
                "destination": h["name"] + (f", {h['branch']}" if h["branch"] else ""), "deadline": rules.to_local_str(db.iso(d))}
    if state == "active":
        nxt = ("Briefly read back blood group, component, units, hospital and deadline, then immediately call "
               "search_inventory and tell the user the best option.")
    else:
        nxt = ("Read back blood group, component, quantity, destination and deadline and ask the user to correct "
               "anything wrong. Explain that hospital staff must verify the prescription before anything is "
               "reserved; you can search stock now.")
    out = ok(rid=rid, version=version, state=state, readback=readback, next_step=nxt)
    if state == "active" and config.AUTO_HOLD:
        out.update(_auto_hold_and_propose(session_id, rid, n))
    if dupes:
        out["possible_duplicate_of"] = dupes
        out["next_step"] += " Also ask whether this repeats an existing request: " + ", ".join(dupes) + "."
    return out


# ------------------------------------------------------------- tool: status

@as_result
def get_request_status(session_id, rid) -> dict:
    with db.read() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        line = _line(con, rid)
        cov = coverage(con, line["id"])
        res = db.rows(con.execute(
            "SELECT r.unit_id, r.status, u.facility_id FROM reservations r JOIN inventory_units u ON u.id=r.unit_id "
            "WHERE r.line_item_id=?", (line["id"],)))
        appts = dict(con.execute("SELECT state, COUNT(*) FROM appointments WHERE request_id=? GROUP BY state",
                                 (rid,)).fetchall())
        props = db.rows(con.execute("SELECT id, kind, state, expires_utc FROM action_proposals WHERE request_id=? "
                                    "AND state IN ('proposed','confirmed')", (rid,)))
        esc = db.rows(con.execute("SELECT reason, created_at FROM escalations WHERE request_id=? AND state='open'",
                                  (rid,)))
        mins = int((dt.datetime.fromisoformat(req["deadline_utc"]) - db.utcnow()).total_seconds() // 60)
    return ok(rid=rid, state=req["state"], version=req["version"], blood_group=rules.spoken_group(line["abo_rh"]),
              component=line["component"], prescribed=line["prescribed_qty"], covered=cov["covered"],
              outstanding=max(0, line["prescribed_qty"] - cov["covered"]),
              external_pending_verification=cov["external_pending_units"],
              allocations=res, donor_appointments=appts,
              donor_note="Donor acceptances are not units: donated blood must be screened, collected and tested.",
              open_actions=props, open_escalations=esc,
              deadline=rules.to_local_str(req["deadline_utc"]), minutes_to_deadline=mins)


# -------------------------------------------------------- tool: inventory

def _inventory_view(con, req: dict, line: dict) -> dict:
    groups = rules.supply_groups(line["abo_rh"], line["component"], bool(req["allow_alternatives"]))
    dest = _hospital(con, req["hospital_id"])
    deadline = dt.datetime.fromisoformat(req["deadline_utc"])
    now = db.utcnow()
    q = (f"SELECT u.*, f.name fname, f.branch fbranch, f.lat, f.lon, f.licence_valid, f.safety_stock_json "
         f"FROM inventory_units u JOIN facilities f ON f.id=u.facility_id WHERE u.component=? "
         f"AND u.abo_rh IN ({','.join('?' * len(groups))}) AND (u.status='available' OR (u.status='held' "
         f"AND u.id IN (SELECT unit_id FROM holds WHERE request_id=? AND state='active')))")
    units = db.rows(con.execute(q, (line["component"], *groups, req["id"])))
    confirmable, provisional, excluded = [], [], {}
    by_bucket = {}
    for u in units:
        if not u["licence_valid"]:
            excluded["facility licence not valid"] = excluded.get("facility licence not valid", 0) + 1
            continue
        exp = dt.datetime.fromisoformat(u["expiry_utc"])
        if exp <= max(deadline, now):
            excluded["expires before it is needed"] = excluded.get("expires before it is needed", 0) + 1
            continue
        by_bucket.setdefault((u["facility_id"], u["abo_rh"]), []).append(u)
    for (fid, grp), us in by_bucket.items():
        safety = json.loads(us[0]["safety_stock_json"]).get(f"{line['component']}|{grp}", 0)
        us.sort(key=lambda x: x["expiry_utc"])  # first-expiring first
        offer = us[:max(0, len(us) - safety)]
        if len(us) > len(offer):
            excluded["held as facility safety stock"] = excluded.get("held as facility safety stock", 0) + len(us) - len(offer)
        for u in offer:
            km = km_between(u["lat"], u["lon"], dest["lat"], dest["lon"])
            item = {"unit_id": u["id"], "facility": f"{u['fname']}, {u['fbranch']}", "group": u["abo_rh"],
                    "exact_match": u["abo_rh"] == line["abo_rh"], "km": km, "travel_min": travel_min(km),
                    "expires": rules.to_local_str(u["expiry_utc"])}
            age_min = (now - dt.datetime.fromisoformat(u["last_verified_utc"])).total_seconds() / 60
            if age_min > config.STOCK_FRESH_MIN:
                item["reason"] = f"stock data {int(age_min // 60)} h old: needs live confirmation from the facility"
                provisional.append(item)
            else:
                confirmable.append(item)
    confirmable.sort(key=lambda i: (not i["exact_match"], i["travel_min"], i["expires"]))
    return {"confirmable": confirmable, "provisional": provisional, "excluded": excluded}


@as_result
def search_inventory(session_id, rid) -> dict:
    """Read-only. Allowed while verification is pending."""
    with db.read() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        line = _line(con, rid)
        view = _inventory_view(con, req, line)
        out_n = outstanding(con, rid)
    verified = req["state"] in VERIFIED_STATES
    nxt = ("Tell the user the best confirmable option in one sentence. Availability is provisional until the "
           "facility confirms. ")
    nxt += ("You may call prepare_reservation with up to the outstanding number of unit_ids."
            if verified else "Reservation must wait until hospital staff verify the prescription.")
    return ok(rid=rid, outstanding=out_n, can_reserve=verified, **view, next_step=nxt)


# ----------------------------------------------------------- tool: donors

def _eligible_donors(con, req: dict, line: dict, radius: int) -> tuple:
    groups = rules.donor_groups(line["abo_rh"], line["component"], bool(req["allow_alternatives"]))
    dest = _hospital(con, req["hospital_id"])
    invited = {r[0] for r in con.execute(
        f"SELECT donor_id FROM appointments WHERE request_id=? AND state IN {OPEN_APPT_STATES}", (req["id"],))}
    today = dt.date.today()
    found, excluded = [], {}
    for d in db.rows(con.execute(f"SELECT * FROM donors WHERE abo_rh IN ({','.join('?' * len(groups))})", groups)):
        km = km_between(d["lat"], d["lon"], dest["lat"], dest["lon"])
        if km > radius:
            continue
        if d["id"] in invited:
            excluded["already invited for this request"] = excluded.get("already invited for this request", 0) + 1
            continue
        good, why = rules.preliminary_donor_eligibility(d, today)
        if not good:
            excluded[why] = excluded.get(why, 0) + 1
            continue
        found.append({"donor_id": d["id"], "group": d["abo_rh"], "km": km, "travel_min": travel_min(km),
                      "language": d["language"]})
    found.sort(key=lambda x: x["travel_min"])
    return found, excluded


@as_result
def find_eligible_donors(session_id, rid, radius) -> dict:
    """Potential consenting candidates within a radius band. Preliminary only."""
    try:
        r = int(radius)
    except (TypeError, ValueError):
        r = config.DONOR_RADIUS_BANDS_KM[0]
    band = next((b for b in config.DONOR_RADIUS_BANDS_KM if b >= r), config.DONOR_RADIUS_BANDS_KM[-1])
    with db.read() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        line = _line(con, rid)
        found, excluded = _eligible_donors(con, req, line, band)
        out_n = outstanding(con, rid)
    nxt_band = next((b for b in config.DONOR_RADIUS_BANDS_KM if b > band), None)
    return ok(rid=rid, radius_km=band, rules_version=config.ELIGIBILITY_RULES["version"], outstanding=out_n,
              candidates=found, excluded=excluded, next_radius_km=nxt_band,
              note=("Preliminary matches only: final eligibility is decided by blood centre staff. "
                    "The number of donors is not the number of usable units."),
              next_step=(f"If outstanding > 0, propose a batch of at most {config.OUTREACH_BATCH_MAX} donor_ids "
                         "with prepare_donor_outreach. If none, try the next radius band or tell the user "
                         "hospital staff are being alerted."))


# --------------------------------------------------------- proposals

def _challenge(kind: str) -> tuple:
    code = "".join(secrets.choice("23456789") for _ in range(config.CODE_DIGITS))
    return code, spoken_challenge(kind, code)


def _create_proposal(con, session_id: str, req: dict, kind: str, ids: list, summary: str) -> dict:
    # A new scope always needs a new confirmation: older open proposals of this kind lapse.
    con.execute("UPDATE action_proposals SET state='cancelled' WHERE request_id=? AND kind=? "
                "AND state IN ('proposed','confirmed')", (req["id"], kind))
    code, spoken = _challenge(kind)
    aid = db.new_id("ACT")
    expires = db.utcnow() + dt.timedelta(seconds=config.CHALLENGE_TTL_S)
    con.execute("INSERT INTO action_proposals(id, session_id, request_id, request_version, kind, scope_json, "
                "challenge_code, nonce, expires_utc, state, idempotency_key, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (aid, session_id, req["id"], req["version"], kind, json.dumps(sorted(ids)), code,
                 secrets.token_hex(16), db.iso(expires), "proposed", f"{aid}:{secrets.token_hex(8)}",
                 db.iso(db.utcnow())))
    db.audit(con, session_id, "action_proposed", req["id"], action_id=aid, kind=kind, scope=sorted(ids),
             request_version=req["version"])
    readback = (f"{summary} To go ahead, please say: \"{spoken}\". "
                f"The code is valid for {config.CHALLENGE_TTL_S} seconds.")
    return ok(aid=aid, rid=req["id"], kind=kind, scope=sorted(ids), challenge_phrase=spoken,
              expires_in_seconds=config.CHALLENGE_TTL_S, readback=readback,
              next_step=("Read the readback aloud, including the exact challenge phrase, then stop and wait. "
                         "The server checks the user's own words; you will get a [SYSTEM] message when it is "
                         "confirmed. Only then call execute_confirmed_action. Never say the action is done before that."))


def _require_verified(req: dict) -> None:
    if req["state"] in ("fully_covered", "delivery_in_progress"):
        raise EngineError("FULLY_COVERED", "The request is fully covered.", "Tell the user no more is needed.")
    if req["state"] not in VERIFIED_STATES:
        raise EngineError("NOT_VERIFIED", f"Request is {req['state']}.",
                          "Tell the user hospital staff must verify the prescription before reserving or "
                          "contacting donors. You can still search stock.")


@as_result
def prepare_reservation(session_id, rid, ids) -> dict:
    """Proposal only: nothing is reserved until confirmed and executed."""
    ids = list(dict.fromkeys(ids or []))
    if not ids:
        raise EngineError("NO_UNITS", "No unit_ids given.", "Call search_inventory and choose unit_ids.")
    with db.tx() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        _require_verified(req)
        line = _line(con, rid)
        out_n = outstanding(con, rid)
        if out_n == 0:
            raise EngineError("FULLY_COVERED", "The request is fully covered.", "Tell the user no more units are needed.")
        if len(ids) > out_n:
            raise EngineError("OVER_COVERAGE", f"Only {out_n} unit(s) are outstanding.",
                              f"Propose at most {out_n} unit(s).")
        view = _inventory_view(con, req, line)
        offer = {u["unit_id"]: u for u in view["confirmable"]}
        bad = [i for i in ids if i not in offer]
        if bad:
            prov = {u["unit_id"]: u["reason"] for u in view["provisional"]}
            why = "; ".join(f"{i}: {prov.get(i, 'not available for confirmed allocation')}" for i in bad)
            raise EngineError("UNIT_NOT_CONFIRMABLE", why, "Call search_inventory again and use confirmable unit_ids only.")
        places = sorted({offer[i]["facility"] for i in ids})
        summary = (f"This will reserve {len(ids)} unit{'s' if len(ids) > 1 else ''} of "
                   f"{rules.spoken_group(line['abo_rh'])} {line['component']} ({', '.join(ids)}) from "
                   f"{'; '.join(places)} for request {rid}. The facility must also approve.")
        return _create_proposal(con, session_id, req, "reserve", ids, summary)


@as_result
def prepare_donor_outreach(session_id, rid, ids) -> dict:
    """Proposal only: no donor is contacted until confirmed and executed."""
    ids = list(dict.fromkeys(ids or []))
    if not ids:
        raise EngineError("NO_DONORS", "No donor_ids given.", "Call find_eligible_donors first.")
    if len(ids) > config.OUTREACH_BATCH_MAX:
        raise EngineError("BATCH_TOO_LARGE", f"At most {config.OUTREACH_BATCH_MAX} donors per batch.",
                          f"Propose at most {config.OUTREACH_BATCH_MAX} donor_ids.")
    with db.tx() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        _require_verified(req)
        line = _line(con, rid)
        if outstanding(con, rid) == 0:
            raise EngineError("FULLY_COVERED", "The request is fully covered.", "Tell the user no outreach is needed.")
        found, _ = _eligible_donors(con, req, line, config.DONOR_RADIUS_BANDS_KM[-1])
        ok_ids = {d["donor_id"]: d for d in found}
        bad = [i for i in ids if i not in ok_ids]
        if bad:
            raise EngineError("DONOR_NOT_ELIGIBLE", "Not currently eligible or already invited: " + ", ".join(bad),
                              "Call find_eligible_donors again and use only listed donor_ids.")
        far = max(ok_ids[i]["km"] for i in ids)
        summary = (f"This will invite {len(ids)} preliminarily eligible donor{'s' if len(ids) > 1 else ''} "
                   f"within {far} km to donate for request {rid}. Donors are not units: donated blood must be "
                   f"screened and tested before use.")
        return _create_proposal(con, session_id, req, "outreach", ids, summary)


# ------------------------------------------------ confirmation service (DB side)

def record_confirmation(aid: str, session_id: str, transcript: str, channel: str = "voice") -> dict:
    """Called ONLY by the confirmation service, never by the agent.

    Validates session binding, state, expiry, request version and the spoken
    challenge. On success the action becomes 'confirmed' (not executed).
    """
    with db.tx() as con:
        a = con.execute("SELECT * FROM action_proposals WHERE id=?", (aid,)).fetchone()
        if a is None:
            return {"status": "rejected", "reason": "UNKNOWN_ACTION"}
        a = dict(a)

        def log(verdict, reason):
            con.execute("INSERT INTO confirmations VALUES (?,?,?,?,?,?,?,?)",
                        (db.new_id("CNF"), aid, session_id, channel, transcript or "", verdict, reason,
                         db.iso(db.utcnow())))
            db.audit(con, session_id, "confirmation_" + verdict, a["request_id"], action_id=aid, reason=reason,
                     channel=channel)

        if a["session_id"] != session_id:
            log("rejected", "SESSION_MISMATCH")
            return {"status": "rejected", "reason": "SESSION_MISMATCH"}
        if a["state"] != "proposed":
            log("rejected", "NOT_OPEN_" + a["state"].upper())
            return {"status": "rejected", "reason": "ALREADY_" + a["state"].upper()}
        if db.utcnow() > dt.datetime.fromisoformat(a["expires_utc"]):
            con.execute("UPDATE action_proposals SET state='expired' WHERE id=?", (aid,))
            log("rejected", "EXPIRED")
            return {"status": "rejected", "reason": "EXPIRED"}
        req = _req(con, a["request_id"])
        if req["version"] != a["request_version"]:
            con.execute("UPDATE action_proposals SET state='cancelled' WHERE id=?", (aid,))
            log("rejected", "STALE_REQUEST")
            return {"status": "rejected", "reason": "STALE_REQUEST"}
        verdict = validate_transcript(transcript, a["kind"], a["challenge_code"])
        attempts = a["attempts"] + 1
        if verdict != "ACCEPT":
            new_state = "rejected" if attempts >= config.MAX_CONFIRM_ATTEMPTS else "proposed"
            con.execute("UPDATE action_proposals SET attempts=?, state=? WHERE id=?", (attempts, new_state, aid))
            log("rejected", verdict)
            return {"status": "rejected", "reason": verdict,
                    "attempts_left": max(0, config.MAX_CONFIRM_ATTEMPTS - attempts)}
        con.execute("UPDATE action_proposals SET attempts=?, state='confirmed', confirmed_utc=? WHERE id=?",
                    (attempts, db.iso(db.utcnow()), aid))
        log("accepted", "CHALLENGE_MATCHED")
        return {"status": "confirmed", "aid": aid, "rid": a["request_id"]}


# ------------------------------------------------------- tool: execute

@as_result
def execute_confirmed_action(session_id, aid) -> dict:
    """Single-use, atomic, idempotent execution of an independently confirmed action."""
    with db.tx() as con:
        a = con.execute("SELECT * FROM action_proposals WHERE id=?", (aid,)).fetchone()
        if a is None:
            raise EngineError("UNKNOWN_ACTION", f"No action {aid}.", "Prepare the action again.")
        a = dict(a)
        if a["session_id"] != session_id:
            db.audit(con, session_id, "execution_denied", a["request_id"], action_id=aid, reason="session mismatch")
            raise EngineError("ACCESS_DENIED", "Not authorised for this action.", "Tell the user you cannot do that.",
                              commit=True)
        if a["state"] == "executed":
            return ok(aid=aid, idempotent_replay=True, **json.loads(a["result_json"]),
                      next_step="This action already ran; do not repeat it. Report the existing result.")
        if a["state"] != "confirmed":
            db.audit(con, session_id, "execution_blocked", a["request_id"], action_id=aid, state=a["state"])
            raise EngineError("NOT_CONFIRMED", f"Action is {a['state']}, not confirmed by the user.",
                              "Ask the user to press and hold Confirm and say the challenge phrase. "
                              "Do not say it is done.", commit=True)
        if (db.utcnow() - dt.datetime.fromisoformat(a["confirmed_utc"])).total_seconds() > config.EXECUTE_WINDOW_S:
            con.execute("UPDATE action_proposals SET state='expired' WHERE id=?", (aid,))
            raise EngineError("CONFIRMATION_STALE", "The confirmation is too old.", "Prepare the action again.",
                              commit=True)
        req = _req(con, a["request_id"])
        if req["version"] != a["request_version"]:
            con.execute("UPDATE action_proposals SET state='cancelled' WHERE id=?", (aid,))
            raise EngineError("STALE_REQUEST", "The request changed after this was confirmed.",
                              "Tell the user the request changed; prepare a new proposal.", commit=True)
        line = _line(con, req["id"])
        scope = json.loads(a["scope_json"])
        out_n = outstanding(con, req["id"])

        def scope_changed(msg):
            con.execute("UPDATE action_proposals SET state='failed', result_json=? WHERE id=?",
                        (json.dumps({"error": msg}), aid))
            db.audit(con, session_id, "execution_scope_changed", req["id"], action_id=aid, why=msg)
            return EngineError("SCOPE_CHANGED", msg, "Re-plan with replan_procurement and propose a new scope; "
                                                     "a new scope needs a new confirmation.", commit=True)

        if out_n == 0:
            raise scope_changed("The request is already fully covered.")
        now = db.iso(db.utcnow())
        if a["kind"] == "reserve":
            if len(scope) > out_n:
                raise scope_changed(f"Only {out_n} unit(s) are now outstanding.")
            offer = {u["unit_id"] for u in _inventory_view(con, req, line)["confirmable"]}
            gone = [u for u in scope if u not in offer]
            if gone:
                raise scope_changed("No longer available: " + ", ".join(gone))
            for uid in scope:
                con.execute("INSERT INTO reservations VALUES (?,?,?,?,?,?,?)",
                            (db.new_id("RSV"), line["id"], uid, aid, "active", now, now))
                con.execute("UPDATE inventory_units SET status='reserved' WHERE id=? AND status IN ('available','held')",
                            (uid,))
                con.execute("UPDATE holds SET state='converted' WHERE unit_id=? AND request_id=? AND state='active'",
                            (uid, req["id"]))
            db.audit(con, "facility", "facility_approval", req["id"], action_id=aid,
                     note="simulated auto-approval (demo); real facilities approve in their own system")
            db.outbox(con, "reservation.created", request_id=req["id"], units=scope)
            result = {"reserved_units": scope}
        else:
            found, _ = _eligible_donors(con, req, line, config.DONOR_RADIUS_BANDS_KM[-1])
            still = {d["donor_id"] for d in found}
            gone = [d for d in scope if d not in still]
            if gone:
                raise scope_changed("No longer eligible or consenting: " + ", ".join(gone))
            for did in scope:
                con.execute("INSERT INTO appointments(id, request_id, donor_id, action_id, state, note, created_at, "
                            "updated_at) VALUES (?,?,?,?,?,?,?,?)",
                            (db.new_id("APT"), req["id"], did, aid, "invited", None, now, now))
            db.outbox(con, "donor.invite", request_id=req["id"], donors=scope,
                      note="simulated: no real message is sent in the prototype")
            result = {"invited_donors": len(scope),
                      "note": "Invitations simulated. Donor responses are not coverage until tested units are allocated."}
        req = _recompute(con, req["id"], session_id)
        result.update({"outstanding": outstanding(con, req["id"]), "request_state": req["state"]})
        con.execute("UPDATE action_proposals SET state='executed', result_json=? WHERE id=?",
                    (json.dumps(result), aid))
        db.audit(con, session_id, "action_executed", req["id"], action_id=aid, kind=a["kind"], scope=scope,
                 idempotency_key=a["idempotency_key"])
        return ok(aid=aid, **result, next_step="Tell the user what was done and what is still outstanding.")


# ------------------------------------------------------- tool: replan

@as_result
def replan_procurement(session_id, rid) -> dict:
    """Read-only plan for the remaining gap."""
    with db.read() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        line = _line(con, rid)
        out_n = outstanding(con, rid)
        mins = int((dt.datetime.fromisoformat(req["deadline_utc"]) - db.utcnow()).total_seconds() // 60)
        if out_n == 0:
            return ok(rid=rid, outstanding=0, plan=["Coverage complete: stop procurement and monitor delivery."])
        view = _inventory_view(con, req, line)
        band = None
        for b in config.DONOR_RADIUS_BANDS_KM:
            if _eligible_donors(con, req, line, b)[0]:
                band = b
                break
        open_inv = con.execute(f"SELECT COUNT(*) FROM appointments WHERE request_id=? AND state IN {OPEN_APPT_STATES}",
                               (rid,)).fetchone()[0]
        esc_open = con.execute("SELECT COUNT(*) FROM escalations WHERE request_id=? AND state='open'",
                               (rid,)).fetchone()[0]
    plan = []
    if req["state"] not in VERIFIED_STATES:
        plan.append("Wait for hospital staff to verify the prescription; search stock meanwhile.")
    if view["confirmable"]:
        ids = [u["unit_id"] for u in view["confirmable"][:out_n]]
        plan.append(f"Reserve tested stock first: prepare_reservation with {ids}.")
    if view["provisional"]:
        plan.append(f"{len(view['provisional'])} unit(s) need live confirmation from the facility "
                    "(coordinator to call); not counted yet.")
    if band:
        plan.append(f"In parallel, invite donors: find_eligible_donors with radius {band} km "
                    f"(max {config.OUTREACH_BATCH_MAX} per batch). Fresh donations take time to test.")
    else:
        plan.append("No eligible donors found within 100 km.")
    urgent = mins <= config.ESCALATE_WITHIN_MIN or (not view["confirmable"] and not band)
    if urgent:
        plan.append("Urgent gap: hospital staff are alerted now; do not wait for donor fallback.")
    return ok(rid=rid, outstanding=out_n, minutes_to_deadline=mins, open_donor_invitations=open_inv,
              escalation_open=bool(esc_open), urgent=urgent, plan=plan,
              next_step="Explain the plan briefly and ask which step to take.")


# --------------------------------------- staff, facility and donor events (demo API)

def _staff_tx(fn):
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except Clarify as c:
            return {"status": "clarify", "error_code": c.code, "question": c.question}
        except EngineError as e:
            return {"status": "error", "error_code": e.code, "message": e.message}
    wrapper.__name__ = fn.__name__
    return wrapper


@_staff_tx
def verify_request(rid: str, allow_alternatives: bool = False, actor: str = "hospital_staff") -> dict:
    """Hospital staff verify prescription, identity and urgency (simulated)."""
    with db.tx() as con:
        req = _req(con, rid)
        if req["state"] != "verification_pending":
            raise EngineError("NOT_PENDING", f"Request is {req['state']}.")
        con.execute("UPDATE requests SET version=version+1, allow_alternatives=?, updated_at=? WHERE id=?",
                    (int(allow_alternatives), db.iso(db.utcnow()), rid))
        db.audit(con, actor, "request_verified", rid, allow_alternatives=allow_alternatives)
        req = _req(con, rid)
        _set_state(con, req, "active", actor, "verified by hospital staff")
        req = _recompute(con, rid, actor)
        return ok(rid=rid, state=req["state"], version=req["version"])


@_staff_tx
def report_external(rid: str, ref: str, units: int, actor: str = "requester") -> dict:
    """Family/hospital reports blood arranged elsewhere: pending until the facility verifies."""
    with db.tx() as con:
        line = _line(con, rid)
        existing = con.execute("SELECT * FROM external_arrangements WHERE line_item_id=? AND ref=?",
                               (line["id"], ref)).fetchone()
        if existing:
            db.audit(con, actor, "external_duplicate_report", rid, ref=ref)
            return ok(ext_id=existing["id"], status_note="already recorded (duplicate report reconciled)",
                      state=existing["status"])
        eid = db.new_id("EXT")
        con.execute("INSERT INTO external_arrangements VALUES (?,?,?,?,?,?)",
                    (eid, line["id"], ref, int(units), "pending_verification", db.iso(db.utcnow())))
        db.audit(con, actor, "external_reported", rid, ext_id=eid, ref=ref, units=units)
        return ok(ext_id=eid, state="pending_verification", outstanding=outstanding(con, rid),
                  note="Not counted as coverage until the facility verifies it.")


@_staff_tx
def set_external(ext_id: str, verified: bool, actor: str = "hospital_staff") -> dict:
    with db.tx() as con:
        e = con.execute("SELECT e.*, l.request_id FROM external_arrangements e JOIN request_line_items l "
                        "ON l.id=e.line_item_id WHERE e.id=?", (ext_id,)).fetchone()
        if e is None:
            raise EngineError("UNKNOWN_EXTERNAL", ext_id)
        con.execute("UPDATE external_arrangements SET status=? WHERE id=?", ("verified" if verified else "failed", ext_id))
        db.audit(con, actor, "external_" + ("verified" if verified else "failed"), e["request_id"], ext_id=ext_id)
        req = _recompute(con, e["request_id"], actor)
        return ok(ext_id=ext_id, outstanding=outstanding(con, e["request_id"]), request_state=req["state"])


def _fail_allocation(con, unit_id: str, unit_status: str, event: str, actor: str) -> dict:
    con.execute("UPDATE inventory_units SET status=? WHERE id=?", (unit_status, unit_id))
    r = con.execute("SELECT r.id, l.request_id FROM reservations r JOIN request_line_items l ON l.id=r.line_item_id "
                    f"WHERE r.unit_id=? AND r.status IN {LIVE_ALLOCATION}", (unit_id,)).fetchone()
    if r is None:
        db.audit(con, actor, event, None, unit_id=unit_id)
        return ok(unit_id=unit_id, affected_request=None)
    con.execute("UPDATE reservations SET status='failed', updated_at=? WHERE id=?", (db.iso(db.utcnow()), r["id"]))
    db.audit(con, actor, event, r["request_id"], unit_id=unit_id)
    db.outbox(con, "allocation.failed", request_id=r["request_id"], unit_id=unit_id, why=event)
    req = _recompute(con, r["request_id"], actor)
    return ok(unit_id=unit_id, affected_request=r["request_id"], outstanding=outstanding(con, r["request_id"]),
              request_state=req["state"])


@_staff_tx
def crossmatch_fail(unit_id: str, actor: str = "hospital_blood_centre") -> dict:
    """Unit unsuitable for this patient: allocation fails, unit returns to stock."""
    with db.tx() as con:
        return _fail_allocation(con, unit_id, "available", "crossmatch_failed", actor)


@_staff_tx
def recall_unit(unit_id: str, actor: str = "blood_centre") -> dict:
    with db.tx() as con:
        return _fail_allocation(con, unit_id, "recalled", "unit_recalled", actor)


@_staff_tx
def confirm_stock(unit_id: str, actor: str = "blood_centre") -> dict:
    """Facility gives a live confirmation that a (stale) unit is really available."""
    with db.tx() as con:
        n = con.execute("UPDATE inventory_units SET last_verified_utc=? WHERE id=? AND status='available'",
                        (db.iso(db.utcnow()), unit_id)).rowcount
        if not n:
            raise EngineError("UNIT_NOT_AVAILABLE", unit_id)
        db.audit(con, actor, "stock_live_confirmed", None, unit_id=unit_id)
        return ok(unit_id=unit_id)


@_staff_tx
def mark_tested(unit_id: str, actor: str = "blood_centre") -> dict:
    with db.tx() as con:
        n = con.execute("UPDATE inventory_units SET status='available', last_verified_utc=? WHERE id=? "
                        "AND status='testing_pending'", (db.iso(db.utcnow()), unit_id)).rowcount
        if not n:
            raise EngineError("NOT_TESTING_PENDING", unit_id)
        db.audit(con, actor, "unit_tested_available", None, unit_id=unit_id)
        return ok(unit_id=unit_id, status="available")


_APPT_FLOW = {
    "invited": {"accepted", "cancelled", "no_show"},
    "accepted": {"scheduled", "cancelled", "no_show"},
    "scheduled": {"screened", "deferred", "cancelled", "no_show"},
    "screened": {"collected", "deferred"},
}


@_staff_tx
def donor_respond(appointment_id: str, new_state: str, actor: str = "donor") -> dict:
    with db.tx() as con:
        ap = con.execute("SELECT * FROM appointments WHERE id=?", (appointment_id,)).fetchone()
        if ap is None:
            raise EngineError("UNKNOWN_APPOINTMENT", appointment_id)
        if new_state not in _APPT_FLOW.get(ap["state"], set()):
            raise EngineError("INVALID_TRANSITION", f"{ap['state']} -> {new_state}")
        note = None
        if new_state == "accepted" and outstanding(con, ap["request_id"]) == 0:
            new_state, note = "cancelled", "late acceptance after coverage: donor thanked respectfully"
        con.execute("UPDATE appointments SET state=?, note=?, updated_at=? WHERE id=?",
                    (new_state, note, db.iso(db.utcnow()), appointment_id))
        db.audit(con, actor, "appointment_" + new_state, ap["request_id"], appointment_id=appointment_id, note=note)
        return ok(appointment_id=appointment_id, state=new_state, note=note,
                  coverage_note="Donor steps do not change coverage until a tested unit is allocated.")


@_staff_tx
def withdraw_consent(donor_id: str, actor: str = "donor") -> dict:
    with db.tx() as con:
        con.execute("UPDATE donors SET consent_withdrawn_at=? WHERE id=?", (db.iso(db.utcnow()), donor_id))
        n = con.execute("UPDATE appointments SET state='cancelled', note='consent withdrawn', updated_at=? "
                        f"WHERE donor_id=? AND state IN {OPEN_APPT_STATES}", (db.iso(db.utcnow()), donor_id)).rowcount
        db.audit(con, actor, "consent_withdrawn", None, donor_id=donor_id, appointments_cancelled=n)
        return ok(donor_id=donor_id, appointments_cancelled=n)


def monitor_tick() -> list:
    """Background monitoring. Returns notifications for live sessions."""
    notes = []
    now = db.utcnow()
    with db.tx() as con:
        for a in db.rows(con.execute("SELECT * FROM action_proposals WHERE state IN ('proposed','confirmed')")):
            limit = (dt.datetime.fromisoformat(a["expires_utc"]) if a["state"] == "proposed" else
                     dt.datetime.fromisoformat(a["confirmed_utc"]) + dt.timedelta(seconds=config.EXECUTE_WINDOW_S))
            if now > limit:
                con.execute("UPDATE action_proposals SET state='expired' WHERE id=?", (a["id"],))
                db.audit(con, "system", "action_expired", a["request_id"], action_id=a["id"])
                notes.append((a["session_id"], f"Action {a['id']} expired before it was confirmed and executed. "
                                               "If it is still needed, prepare it again."))
        cutoff = db.iso(now - dt.timedelta(seconds=config.DONOR_RESPONSE_WINDOW_S))
        for ap in db.rows(con.execute("SELECT a.*, r.session_id FROM appointments a JOIN requests r ON r.id=a.request_id "
                                      "WHERE a.state='invited' AND a.created_at < ?", (cutoff,))):
            con.execute("UPDATE appointments SET state='no_show', note='no response within window', updated_at=? "
                        "WHERE id=?", (db.iso(now), ap["id"]))
            db.audit(con, "system", "invitation_timed_out", ap["request_id"], appointment_id=ap["id"])
            notes.append((ap["session_id"], f"A donor invitation for {ap['request_id']} got no response in time. "
                                            "Call replan_procurement and tell the user the next step."))
        for r in db.rows(con.execute("SELECT * FROM requests WHERE state IN ('active','partially_covered','reopened')")):
            mins = (dt.datetime.fromisoformat(r["deadline_utc"]) - now).total_seconds() / 60
            if mins > config.ESCALATE_WITHIN_MIN or outstanding(con, r["id"]) == 0:
                continue
            if con.execute("SELECT 1 FROM escalations WHERE request_id=? AND state='open'", (r["id"],)).fetchone():
                continue
            con.execute("INSERT INTO escalations VALUES (?,?,?,?,?)",
                        (db.new_id("ESC"), r["id"], f"gap open {int(mins)} min before deadline", "open", db.iso(now)))
            db.audit(con, "system", "escalated_to_hospital_staff", r["id"], minutes_to_deadline=int(mins))
            _set_state(con, r, "escalated", "system", "urgent gap near deadline")
            db.outbox(con, "escalation.created", request_id=r["id"])
            notes.append((r["session_id"], f"Request {r['id']} still has a gap {int(mins)} minutes before the "
                                           "deadline. Hospital staff have been alerted. Tell the user."))
    notes.extend(expire_holds())
    return notes


def snapshot(session_id: str | None = None) -> dict:
    with db.read() as con:
        q = "SELECT * FROM requests" + (" WHERE session_id=?" if session_id else "") + " ORDER BY created_at DESC"
        reqs = db.rows(con.execute(q, (session_id,) if session_id else ()))
        for r in reqs:
            line = _line(con, r["id"])
            cov = coverage(con, line["id"])
            r.update(group=line["abo_rh"], component=line["component"], prescribed=line["prescribed_qty"],
                     covered=cov["covered"], external_pending=cov["external_pending_units"],
                     outstanding=max(0, line["prescribed_qty"] - cov["covered"]),
                     deadline_local=rules.to_local_str(r["deadline_utc"]))
            r["allocations"] = db.rows(con.execute(
                "SELECT unit_id, status FROM reservations WHERE line_item_id=?", (line["id"],)))
            r["externals"] = db.rows(con.execute(
                "SELECT id, ref, units, status FROM external_arrangements WHERE line_item_id=?", (line["id"],)))
            r["appointments"] = db.rows(con.execute(
                "SELECT a.id, a.donor_id, d.first_name, a.state, a.note, a.share_consent FROM appointments a "
                "JOIN donors d ON d.id=a.donor_id WHERE a.request_id=?", (r["id"],)))
            r["connections"] = connections_for_request(con, r["id"])
        props = db.rows(con.execute(
            "SELECT id, session_id, request_id, kind, scope_json, state, expires_utc, attempts FROM action_proposals "
            + ("WHERE session_id=? " if session_id else "") + "ORDER BY created_at DESC LIMIT 20",
            (session_id,) if session_id else ()))
        for p in props:  # the challenge phrase is shown to the user who must say it
            row = con.execute("SELECT challenge_code, kind FROM action_proposals WHERE id=?", (p["id"],)).fetchone()
            p["challenge_phrase"] = spoken_challenge(row["kind"], row["challenge_code"])
        audit = db.rows(con.execute("SELECT seq, at, actor, event, request_id, detail_json FROM audit_logs "
                                    "ORDER BY seq DESC LIMIT 60"))
        units = db.rows(con.execute("SELECT id, facility_id, component, abo_rh, status FROM inventory_units"))
        esc = db.rows(con.execute("SELECT * FROM escalations ORDER BY created_at DESC"))
    return {"requests": reqs, "proposals": props, "audit": audit, "units": units, "escalations": esc}


# ================================================================ v3 additions
# Natural inline confirmation helpers, donor voice calls and direct connect.

def open_proposal(session_id: str) -> dict | None:
    """The newest still-open proposal of this session (for inline spoken confirmation)."""
    with db.read() as con:
        r = con.execute("SELECT id, kind, challenge_code, request_id FROM action_proposals WHERE session_id=? "
                        "AND state='proposed' ORDER BY created_at DESC LIMIT 1", (session_id,)).fetchone()
    return dict(r) if r else None


def cancel_proposal(aid: str, session_id: str, reason: str) -> dict:
    with db.tx() as con:
        n = con.execute("UPDATE action_proposals SET state='cancelled' WHERE id=? AND session_id=? AND state='proposed'",
                        (aid, session_id)).rowcount
        if n:
            a = con.execute("SELECT request_id, kind FROM action_proposals WHERE id=?", (aid,)).fetchone()
            db.audit(con, session_id, "action_declined_by_user", a["request_id"], action_id=aid, reason=reason)
            if a["kind"] == "reserve":
                _release_holds(con, a["request_id"], session_id, "user declined the allocation")
    return {"status": "cancelled" if n else "not_open", "aid": aid}


def set_profile(session_id: str, name: str, phone: str) -> dict:
    ensure_session(session_id)
    with db.tx() as con:
        con.execute("UPDATE sessions SET contact_name=?, contact_phone=? WHERE id=?",
                    ((name or "").strip()[:60], (phone or "").strip()[:20], session_id))
        db.audit(con, session_id, "profile_updated", None)
    return ok(session_id=session_id)


def _connect_if_ready(con, appointment_id: str) -> dict | None:
    """Exchange contacts only when the donor accepted with consent AND the requester consented."""
    ap = con.execute("SELECT a.*, r.contact_consent, r.session_id, r.id rid FROM appointments a "
                     "JOIN requests r ON r.id=a.request_id WHERE a.id=?", (appointment_id,)).fetchone()
    if ap is None or ap["state"] != "accepted" or not ap["share_consent"] or not ap["contact_consent"]:
        return None
    if con.execute("SELECT 1 FROM connections WHERE appointment_id=?", (appointment_id,)).fetchone():
        return None
    cid = db.new_id("CON")
    con.execute("INSERT INTO connections VALUES (?,?,?,?,?,?)",
                (cid, ap["rid"], appointment_id, ap["donor_id"], "shared", db.iso(db.utcnow())))
    db.audit(con, "system", "contact_exchanged", ap["rid"], connection_id=cid, donor_id=ap["donor_id"],
             basis="donor consent + requester consent")
    db.outbox(con, "contact.exchange", request_id=ap["rid"], donor_id=ap["donor_id"],
              note="simulated: the prototype shows the contact cards in the apps; no SMS is sent")
    d = con.execute("SELECT first_name FROM donors WHERE id=?", (ap["donor_id"],)).fetchone()
    return {"connection_id": cid, "rid": ap["rid"], "session_id": ap["session_id"], "donor_id": ap["donor_id"],
            "donor_first_name": d["first_name"]}


DONATION_NOTE = ("The donor donates at a licensed blood centre after screening; the blood is tested before use. "
                 "No payment may be asked for or offered.")


@as_result
def set_contact_sharing(session_id, rid, consent) -> dict:
    """Requester's consent to exchange contact details with donors who also agree."""
    consent = consent if isinstance(consent, bool) else str(consent).lower() in ("true", "yes", "1")
    made = []
    with db.tx() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        con.execute("UPDATE requests SET contact_consent=?, updated_at=? WHERE id=?",
                    (int(consent), db.iso(db.utcnow()), rid))
        db.audit(con, session_id, "requester_contact_consent", rid, consent=consent)
        if consent:
            for (apt,) in con.execute("SELECT id FROM appointments WHERE request_id=? AND state='accepted' "
                                      "AND share_consent=1", (rid,)).fetchall():
                c = _connect_if_ready(con, apt)
                if c:
                    made.append(c["donor_first_name"])
    return ok(rid=rid, contact_consent=consent, connected_now=made,
              next_step=("Confirm the user's choice in one sentence. " + (
                  f"Tell them they are now connected with {', '.join(made)}: the contact details are on their "
                  "screen. Do not read phone numbers aloud. " + DONATION_NOTE if made else
                  "Contacts are exchanged only with donors who also agree.")))


def invitations() -> list:
    """Open donor invitations (for the simulated donor phone)."""
    with db.read() as con:
        return db.rows(con.execute(
            "SELECT a.id appointment_id, a.donor_id, d.first_name, d.abo_rh, d.language, a.request_id "
            "FROM appointments a JOIN donors d ON d.id=a.donor_id WHERE a.state='invited' ORDER BY a.created_at"))


def donor_briefing(appointment_id: str) -> dict | None:
    with db.read() as con:
        r = con.execute(
            "SELECT a.id, a.state, a.donor_id, d.first_name, d.language, d.lat, d.lon, l.abo_rh, l.component, "
            "r.deadline_utc, r.id rid, f.name hname, f.branch hbranch, f.lat hlat, f.lon hlon "
            "FROM appointments a JOIN donors d ON d.id=a.donor_id JOIN requests r ON r.id=a.request_id "
            "JOIN request_line_items l ON l.request_id=r.id JOIN facilities f ON f.id=r.hospital_id WHERE a.id=?",
            (appointment_id,)).fetchone()
    if r is None:
        return None
    return {"appointment_id": r["id"], "state": r["state"], "donor_id": r["donor_id"], "first_name": r["first_name"],
            "language": r["language"], "blood_group": rules.spoken_group(r["abo_rh"]), "component": r["component"],
            "hospital": r["hname"] + (f", {r['hbranch']}" if r["hbranch"] else ""), "needed_by": rules.to_local_str(r["deadline_utc"]),
            "km": km_between(r["lat"], r["lon"], r["hlat"], r["hlon"])}


def donor_reply(appointment_id: str, will_donate: bool, share_contact: bool, actor: str = "donor") -> dict:
    """Donor's answer (by voice call or app). Returns status plus who to notify."""
    will_donate = will_donate if isinstance(will_donate, bool) else str(will_donate).lower() in ("true", "yes", "1")
    share_contact = share_contact if isinstance(share_contact, bool) else str(share_contact).lower() in ("true", "yes", "1")
    with db.tx() as con:
        ap = con.execute("SELECT a.*, r.session_id FROM appointments a JOIN requests r ON r.id=a.request_id "
                         "WHERE a.id=?", (appointment_id,)).fetchone()
        if ap is None:
            return {"status": "error", "error_code": "UNKNOWN_APPOINTMENT"}
        if ap["state"] != "invited":
            return {"status": "error", "error_code": "NOT_OPEN", "state": ap["state"]}
        now = db.iso(db.utcnow())
        connection = None
        if not will_donate:
            state, note = "cancelled", "donor declined"
        elif outstanding(con, ap["request_id"]) == 0:
            state, note = "cancelled", "late acceptance after coverage: donor thanked respectfully"
        else:
            state, note = "accepted", None
        con.execute("UPDATE appointments SET state=?, note=?, share_consent=?, updated_at=? WHERE id=?",
                    (state, note, int(share_contact and state == "accepted"), now, appointment_id))
        db.audit(con, actor, "donor_" + ("accepted" if state == "accepted" else "declined_or_not_needed"),
                 ap["request_id"], appointment_id=appointment_id, share_contact=share_contact, note=note)
        if state == "accepted":
            connection = _connect_if_ready(con, appointment_id)
            consent = con.execute("SELECT contact_consent FROM requests WHERE id=?",
                                  (ap["request_id"],)).fetchone()[0]
        d = con.execute("SELECT first_name FROM donors WHERE id=?", (ap["donor_id"],)).fetchone()["first_name"]
    if state != "accepted":
        msg = (f"Donor {d} ({ap['donor_id']}) " + ("declined." if not will_donate else
               "offered to help, but the request is already covered; they were thanked.")
               + " Call replan_procurement if units are still needed.")
    elif connection:
        msg = (f"Donor {d} ({ap['donor_id']}) agreed to donate and both sides agreed to share contacts. Their "
               f"contact details are now on the user's screen. Do not read the number aloud. {DONATION_NOTE}")
    elif share_contact and not consent:
        msg = (f"Donor {d} ({ap['donor_id']}) agreed to donate and is happy to share contact details. Ask the user "
               f"whether they agree to share their phone number with {d}; if yes, call set_contact_sharing with "
               f"consent true for request {ap['request_id']}.")
    else:
        msg = (f"Donor {d} ({ap['donor_id']}) agreed to donate but prefers not to share contact details; the blood "
               "centre will coordinate the appointment. Remember: a donor is not a unit until blood is tested.")
    return {"status": "ok", "state": state, "connected": bool(connection), "notify_session": ap["session_id"],
            "notify_text": msg}


def connections_for_request(con, rid: str) -> list:
    return db.rows(con.execute(
        "SELECT c.id, c.donor_id, d.first_name donor_name, d.phone donor_phone, c.created_at FROM connections c "
        "JOIN donors d ON d.id=c.donor_id WHERE c.request_id=? AND c.state='shared'", (rid,)))


def donor_view(donor_id: str) -> dict:
    """What the donor's phone shows: open invitations and contacts shared with them."""
    with db.read() as con:
        inv = db.rows(con.execute("SELECT id appointment_id, request_id, state FROM appointments WHERE donor_id=? "
                                  "ORDER BY created_at DESC", (donor_id,)))
        shared = db.rows(con.execute(
            "SELECT c.id, c.request_id, s.contact_name requester_name, s.contact_phone requester_phone, "
            "f.name || CASE WHEN f.branch != '' THEN ', ' || f.branch ELSE '' END hospital FROM connections c JOIN requests r ON r.id=c.request_id "
            "JOIN sessions s ON s.id=r.session_id JOIN facilities f ON f.id=r.hospital_id "
            "WHERE c.donor_id=? AND c.state='shared'", (donor_id,)))
    return {"donor_id": donor_id, "appointments": inv, "contacts": shared, "note": DONATION_NOTE}



# ================================================================ v4 additions
# Network-wide holds, any hospital, request dashboard, profile and donor self-registration.

def _release_holds(con, rid: str, actor: str, why: str, state: str = "released") -> int:
    held = [r[0] for r in con.execute("SELECT unit_id FROM holds WHERE request_id=? AND state='active'", (rid,))]
    for uid in held:
        con.execute("UPDATE inventory_units SET status='available' WHERE id=? AND status='held'", (uid,))
    con.execute(f"UPDATE holds SET state=? WHERE request_id=? AND state='active'", (state, rid))
    if held:
        db.audit(con, actor, "network_hold_" + state, rid, units=held, why=why)
        db.outbox(con, "inventory.hold_released", request_id=rid, units=held)
    return len(held)


def _auto_hold_and_propose(session_id: str, rid: str, units: int) -> dict:
    """Block the best available units across the partner network for this request, then prepare the
    allocation. The block is temporary (HOLD_TTL_S) and is not coverage; allocation still needs the
    caller's spoken code."""
    with db.tx() as con:
        req = _req(con, rid)
        line = _line(con, rid)
        view = _inventory_view(con, req, line)
        best = view["confirmable"][:units]
        if not best:
            return {"network_hold": {"units": [], "message": "No tested stock is available in the partner network "
                                                              "right now."},
                    "next_step": ("Tell the user no tested stock is free in the connected network right now and offer "
                                  "to find donors (find_eligible_donors). Hospital staff are alerted if it is urgent.")}
        exp = db.iso(db.utcnow() + dt.timedelta(seconds=config.HOLD_TTL_S))
        ids = []
        for u in best:
            n = con.execute("UPDATE inventory_units SET status='held' WHERE id=? AND status='available'",
                            (u["unit_id"],)).rowcount
            if n:
                con.execute("INSERT INTO holds VALUES (?,?,?,?,?,?)",
                            (db.new_id("HLD"), rid, u["unit_id"], exp, "active", db.iso(db.utcnow())))
                ids.append(u["unit_id"])
        db.audit(con, "system", "network_hold_placed", rid, units=ids, expires=exp,
                 note="blocked across the partner network; not coverage until allocated")
        db.outbox(con, "inventory.hold_placed", request_id=rid, units=ids)
    places = sorted({u["facility"] for u in best if u["unit_id"] in ids})
    p = prepare_reservation(session_id, rid, ids)
    hold = {"units": ids, "places": places, "expires_in_minutes": config.HOLD_TTL_S // 60,
            "message": f"Blocked {len(ids)} of {units} unit(s) at {'; '.join(places)} for this request."}
    if p.get("status") != "ok":
        return {"network_hold": hold}
    still = units - len(ids)
    return {"network_hold": hold, "aid": p["aid"], "challenge_phrase": p["challenge_phrase"],
            "expires_in_seconds": p["expires_in_seconds"], "readback_allocation": p["readback"],
            "next_step": ("Briefly read back the request, then tell the user you have already blocked "
                          f"{len(ids)} unit(s) at {'; '.join(places)} so nobody else can take them, and read "
                          "readback_allocation including the exact code phrase. Then wait." +
                          (f" {still} more unit(s) are still needed: after this, offer donors." if still > 0 else ""))}


@as_result
def save_language(session_id, language) -> dict:
    """The caller's preferred language (kept in their profile)."""
    lang = (language or "").strip()[:40]
    if not lang:
        raise Clarify("CLARIFY_LANGUAGE", "Which language are you most comfortable with?")
    ensure_session(session_id)
    with db.tx() as con:
        con.execute("UPDATE sessions SET language=? WHERE id=?", (lang, session_id))
        prof = json.loads(con.execute("SELECT profile_json FROM sessions WHERE id=?", (session_id,)).fetchone()[0]
                          or "{}")
        prof["language"] = lang
        con.execute("UPDATE sessions SET profile_json=? WHERE id=?", (json.dumps(prof), session_id))
        db.audit(con, session_id, "language_set", None, language=lang)
    return ok(language=lang, next_step=f"Continue the conversation in {lang}. Ask how you can help.")


PROFILE_FIELDS = ("name", "phone", "email", "city", "age", "gender", "blood_group", "emergency_contact",
                  "language", "is_donor", "group_confirmed", "last_donation_date")


def get_profile(session_id: str) -> dict:
    ensure_session(session_id)
    with db.read() as con:
        r = con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        prof = json.loads(r["profile_json"] or "{}")
        prof.setdefault("name", r["contact_name"] or "")
        prof.setdefault("phone", r["contact_phone"] or "")
        if r["language"]:
            prof["language"] = r["language"]
        d = con.execute("SELECT id FROM donors WHERE session_id=?", (session_id,)).fetchone()
        prof["donor_id"] = d["id"] if d else None
    return prof


def set_full_profile(session_id: str, data: dict) -> dict:
    ensure_session(session_id)
    prof = get_profile(session_id)
    for k in PROFILE_FIELDS:
        if k in data:
            prof[k] = data[k]
    prof.pop("donor_id", None)
    donor_id = None
    with db.tx() as con:
        con.execute("UPDATE sessions SET profile_json=?, contact_name=?, contact_phone=?, language=? WHERE id=?",
                    (json.dumps(prof), str(prof.get("name", ""))[:60], str(prof.get("phone", ""))[:20],
                     prof.get("language") or None, session_id))
        db.audit(con, session_id, "profile_updated", None)
        existing = con.execute("SELECT id FROM donors WHERE session_id=?", (session_id,)).fetchone()
        wants = bool(prof.get("is_donor"))
        try:
            group = rules.parse_group(str(prof.get("blood_group", "")))
        except Exception:
            group = None
        if wants and group:
            try:
                age = int(prof.get("age") or 0)
            except ValueError:
                age = 0
            if existing:
                donor_id = existing["id"]
                con.execute("UPDATE donors SET first_name=?, abo_rh=?, verified_group=?, age=?, last_donation_date=?, "
                            "available=1, language=?, consent_contact=1, consent_withdrawn_at=NULL, phone=? WHERE id=?",
                            (str(prof.get("name") or "Donor").split()[0], group, int(bool(prof.get("group_confirmed"))),
                             age, prof.get("last_donation_date") or None, prof.get("language") or "en",
                             prof.get("phone"), donor_id))
            else:
                donor_id = "D-" + secrets.token_hex(3).upper()
                con.execute("INSERT INTO donors(id, first_name, abo_rh, verified_group, age, lat, lon, "
                            "last_donation_date, deferred_until, available, language, consent_contact, "
                            "consent_withdrawn_at, phone, session_id) VALUES (?,?,?,?,?,?,?,?,NULL,1,?,1,NULL,?,?)",
                            (donor_id, str(prof.get("name") or "Donor").split()[0], group,
                             int(bool(prof.get("group_confirmed"))), age, config.CITY_LAT + 0.02,
                             config.CITY_LON - 0.02, prof.get("last_donation_date") or None,
                             prof.get("language") or "en", prof.get("phone"), session_id))
                db.audit(con, session_id, "donor_registered", None, donor_id=donor_id)
        elif existing and not wants:
            con.execute("UPDATE donors SET available=0 WHERE id=?", (existing["id"],))
            db.audit(con, session_id, "donor_paused", None, donor_id=existing["id"])
    out = get_profile(session_id)
    out["status"] = "ok"
    if prof.get("is_donor") and not donor_id:
        out["warning"] = "Add a valid blood group (for example B+) to register as a donor."
    return out


_EVENT_TEXT = {
    "request_created": "Request created", "request_auto_verified": "Request verified",
    "request_verified": "Verified by hospital staff", "network_hold_placed": "Units blocked in the network",
    "network_hold_released": "Network block released", "network_hold_expired": "Network block expired",
    "action_proposed": "Waiting for your spoken approval", "confirmation_accepted": "You approved",
    "confirmation_rejected": "Approval not accepted", "action_executed": "Done",
    "facility_approval": "Blood centre approved", "request_state_changed": "Status changed",
    "requester_contact_consent": "Contact sharing choice saved", "donor_accepted": "A donor agreed",
    "donor_declined_or_not_needed": "A donor could not help", "contact_exchanged": "Connected with a donor",
    "escalated_to_hospital_staff": "Escalated to hospital staff", "crossmatch_failed": "A unit failed crossmatch",
    "unit_recalled": "A unit was recalled", "external_reported": "Blood arranged elsewhere reported",
    "external_verified": "External blood verified", "request_cancelled": "Request cancelled",
    "action_declined_by_user": "You declined", "action_expired": "Approval timed out",
    "procurement_stopped": "Search stopped: fully covered",
}


def _timeline(con, rid: str) -> list:
    out = []
    for a in db.rows(con.execute("SELECT at, actor, event, detail_json FROM audit_logs WHERE request_id=? ORDER BY seq",
                                 (rid,))):
        d = json.loads(a["detail_json"] or "{}")
        text = _EVENT_TEXT.get(a["event"], a["event"].replace("_", " ").capitalize())
        if a["event"] == "request_state_changed":
            text = f"Status: {str(d.get('new', '')).replace('_', ' ')}"
        elif a["event"] == "action_executed":
            text = "Units allocated" if d.get("kind") == "reserve" else "Donors invited"
        elif a["event"] == "network_hold_placed":
            text = f"{len(d.get('units', []))} unit(s) blocked in the network"
        out.append({"at": a["at"], "local": rules.to_local_str(a["at"]), "text": text, "actor": a["actor"]})
    return out


def requests_list(session_id: str) -> list:
    snap = snapshot(session_id)
    out = []
    with db.read() as con:
        for r in snap["requests"]:
            h = con.execute("SELECT name, branch, in_network FROM facilities WHERE id=?", (r["hospital_id"],)).fetchone()
            holds = con.execute("SELECT COUNT(*) FROM holds WHERE request_id=? AND state='active'", (r["id"],)).fetchone()[0]
            out.append({"id": r["id"], "state": r["state"], "group": rules.spoken_group(r["group"]),
                        "group_code": r["group"], "component": r["component"], "prescribed": r["prescribed"],
                        "covered": r["covered"], "outstanding": r["outstanding"], "held": holds,
                        "hospital": (h["name"] + (", " + h["branch"] if h["branch"] else "")) if h else "",
                        "hospital_in_network": bool(h["in_network"]) if h else False,
                        "deadline": r["deadline_local"], "created": rules.to_local_str(r["created_at"]),
                        "donors": len(r["appointments"]), "connections": len(r["connections"])})
    return out


@as_result
def request_detail(session_id, rid) -> dict:
    with db.read() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
    base = next((x for x in requests_list(session_id) if x["id"] == rid), None)
    snap = next(r for r in snapshot(session_id)["requests"] if r["id"] == rid)
    with db.read() as con:
        alloc = db.rows(con.execute(
            "SELECT r.unit_id, r.status, f.name || CASE WHEN f.branch != '' THEN ', ' || f.branch ELSE '' END facility FROM reservations r "
            "JOIN inventory_units u ON u.id=r.unit_id JOIN facilities f ON f.id=u.facility_id "
            "JOIN request_line_items l ON l.id=r.line_item_id WHERE l.request_id=?", (rid,)))
        holds = db.rows(con.execute(
            "SELECT h.unit_id, h.state, h.expires_utc, f.name || CASE WHEN f.branch != '' THEN ', ' || f.branch ELSE '' END facility FROM holds h "
            "JOIN inventory_units u ON u.id=h.unit_id JOIN facilities f ON f.id=u.facility_id "
            "WHERE h.request_id=? AND h.state='active'", (rid,)))
        for h in holds:
            h["expires"] = rules.to_local_str(h["expires_utc"])
        props = db.rows(con.execute("SELECT id, kind, challenge_code, expires_utc FROM action_proposals "
                                    "WHERE request_id=? AND state='proposed' ORDER BY created_at DESC LIMIT 1", (rid,)))
        timeline = _timeline(con, rid)
    pending = None
    if props:
        p = props[0]
        pending = {"aid": p["id"], "kind": p["kind"], "phrase": spoken_challenge(p["kind"], p["challenge_code"]),
                   "expires_utc": p["expires_utc"]}
    return ok(**base, reason=snap["reason"], age=snap["age"], allocations=alloc, holds=holds,
              appointments=snap["appointments"], connection_cards=snap["connections"],
              externals=snap["externals"], pending_approval=pending, timeline=timeline,
              can_cancel=snap["state"] not in ("cancelled", "accepted_closed"))


@as_result
def cancel_request(session_id, rid, reason="cancelled by requester") -> dict:
    with db.tx() as con:
        req = _req(con, rid)
        _authorize(con, session_id, req)
        if req["state"] in ("cancelled", "accepted_closed"):
            raise EngineError("NOT_OPEN", f"Request is {req['state']}.")
        _release_holds(con, rid, session_id, "request cancelled")
        line = _line(con, rid)
        rel = [r[0] for r in con.execute(f"SELECT unit_id FROM reservations WHERE line_item_id=? "
                                         f"AND status IN {LIVE_ALLOCATION}", (line["id"],))]
        for uid in rel:
            con.execute("UPDATE inventory_units SET status='available' WHERE id=? AND status='reserved'", (uid,))
        con.execute(f"UPDATE reservations SET status='released', updated_at=? WHERE line_item_id=? "
                    f"AND status IN {LIVE_ALLOCATION}", (db.iso(db.utcnow()), line["id"]))
        con.execute("UPDATE action_proposals SET state='cancelled' WHERE request_id=? AND state IN ('proposed','confirmed')",
                    (rid,))
        con.execute("UPDATE appointments SET state='cancelled', note='request cancelled: donor informed', updated_at=? "
                    f"WHERE request_id=? AND state IN {OPEN_APPT_STATES}", (db.iso(db.utcnow()), rid))
        _set_state(con, req, "cancelled", session_id, reason)
        db.audit(con, session_id, "request_cancelled", rid, released_units=rel, reason=reason)
    return ok(rid=rid, state="cancelled", released_units=rel)


def network_summary() -> list:
    with db.read() as con:
        facs = db.rows(con.execute("SELECT id, name, branch, kind, licence_valid, in_network FROM facilities "
                                   "WHERE in_network=1 ORDER BY kind, name, branch"))
        for f in facs:
            f["stock"] = {f"{r['abo_rh']}": r["n"] for r in db.rows(con.execute(
                "SELECT abo_rh, COUNT(*) n FROM inventory_units WHERE facility_id=? AND status='available' "
                "AND component='PRBC' GROUP BY abo_rh", (f["id"],)))}
            f["available_units"] = con.execute("SELECT COUNT(*) FROM inventory_units WHERE facility_id=? "
                                               "AND status='available'", (f["id"],)).fetchone()[0]
            f["blocked_units"] = con.execute("SELECT COUNT(*) FROM inventory_units WHERE facility_id=? "
                                             "AND status IN ('held','reserved')", (f["id"],)).fetchone()[0]
    return facs


def expire_holds() -> list:
    notes = []
    now = db.iso(db.utcnow())
    with db.tx() as con:
        rids = [r[0] for r in con.execute("SELECT DISTINCT request_id FROM holds WHERE state='active' AND expires_utc < ?",
                                          (now,))]
        for rid in rids:
            n = _release_holds(con, rid, "system", "hold time limit reached", state="expired")
            sid = con.execute("SELECT session_id FROM requests WHERE id=?", (rid,)).fetchone()[0]
            notes.append((sid, f"The network block on {n} unit(s) for {rid} expired because it was not allocated. "
                               "If blood is still needed, call replan_procurement."))
    return notes
