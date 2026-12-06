"""Gemini Live function declarations: the spec's eight tools (section 10) + one v3 extension.

Parameter names and types follow the spec exactly
(S=string, I=integer, A=array of strings). The ADK typed functions in
tools.py must match; tests/test_toolspec.py enforces it. There is no
model-callable tool that confirms or authorises anything.
"""

from .rules import COMPONENTS, GROUPS


def S(desc, enum=None):
    d = {"type": "STRING", "description": desc}
    if enum:
        d["enum"] = list(enum)
    return d


def I(desc, lo=None, hi=None):
    d = {"type": "INTEGER", "description": desc}
    if lo is not None:
        d["minimum"] = lo
    if hi is not None:
        d["maximum"] = hi
    return d


def B(desc):
    return {"type": "BOOLEAN", "description": desc}


def A(desc):
    return {"type": "ARRAY", "items": {"type": "STRING"}, "description": desc}


def fn(name, desc, props, kind):
    return {"name": name, "description": f"[{kind}] {desc}",
            "parameters": {"type": "OBJECT", "properties": props, "required": list(props)}}


TOOLS = [
    fn("create_blood_request",
       "Create a blood request from what the user said. It is verified, and the best available units in the partner "
       "network are blocked automatically; allocating them still needs the user's spoken code (challenge_phrase "
       "in the result). If the result has status 'clarify', ask the question and do not guess.",
       {"age": I("Patient age in years.", 0, 120),
        "group": S("Prescribed ABO and Rh group exactly as confirmed by the user, e.g. 'B-'. Never guess Rh.", GROUPS),
        "component": S("Prescribed component. Ask if not stated; 'blood' or 'bottles' is not enough.", COMPONENTS),
        "units": I("Prescribed number of units.", 1, 20),
        "hospital": S("Receiving hospital name and branch or area exactly as the user said it. Any hospital is "
                      "accepted; partner hospitals are matched automatically."),
        "reason": S("Clinical reason in a few words, e.g. 'planned surgery' or 'accident'."),
        "deadline": S("Exact needed-by date and time in ISO 8601 with timezone, e.g. 2026-12-06T08:00+05:30. "
                      "Convert 'tomorrow 8 AM' using the current local time and read it back.")},
       "WRITE: draft"),
    fn("get_request_status", "Authorised read of a request: state, covered and outstanding units, actions, "
       "appointments and escalations.", {"rid": S("Request id, e.g. R-1A2B3C.")}, "READ"),
    fn("search_inventory", "Search approved (simulated) stock for the request. Confirmable units can be "
       "proposed; provisional units need live confirmation from the facility first.",
       {"rid": S("Request id.")}, "READ"),
    fn("find_eligible_donors", "List potential consenting donors within a radius band (5, 15, 30, 50 or 100 km). "
       "Preliminary only; donors are not units.",
       {"rid": S("Request id."), "radius": I("Radius in km: 5, 15, 30, 50 or 100.", 1, 100)}, "READ"),
    fn("prepare_reservation", "PROPOSAL ONLY: prepares a reservation of specific unit ids and returns a "
       "read-back with a spoken challenge. Nothing is reserved.",
       {"rid": S("Request id."), "ids": A("Unit ids from search_inventory 'confirmable', at most the outstanding count.")},
       "PROPOSE"),
    fn("prepare_donor_outreach", "PROPOSAL ONLY: prepares invitations to a bounded batch of donors and returns a "
       "read-back with a spoken challenge. No donor is contacted.",
       {"rid": S("Request id."), "ids": A("Donor ids from find_eligible_donors, at most 5.")}, "PROPOSE"),
    fn("execute_confirmed_action", "Execute an action ONLY after the system tells you the user confirmed it "
       "through the separate confirmation service. Fails safely if not confirmed, expired or out of date.",
       {"aid": S("Action id from a prepare_* result.")}, "EXECUTE"),
    fn("replan_procurement", "Read-only plan for the remaining gap: stock, donor bands, escalation.",
       {"rid": S("Request id.")}, "READ"),
    # v3 extension (not in the original spec's eight): direct donor connection, consent-based.
    fn("set_contact_sharing", "Record the user's explicit answer to: 'May we share your phone number with donors "
       "who agree to donate and also agree to share theirs?' Contacts are exchanged only when both agree. "
       "Call only after the user clearly answers.",
       {"rid": S("Request id."), "consent": B("True only if the user clearly said yes.")}, "WRITE: consent"),
    fn("save_language", "Save the language the user said they are most comfortable with, then speak it.",
       {"language": S("Language name in English, e.g. 'Telugu', 'Hindi', 'English', 'Tamil'.")}, "WRITE: profile"),
]

BY_NAME = {t["name"]: t for t in TOOLS}
