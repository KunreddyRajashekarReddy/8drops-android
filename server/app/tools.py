"""The eight ADK typed functions the voice agent may call (spec section 10).

Each is a thin gateway to engine.py, bound to the caller's session (taken
from the ADK session state, never from the model). Signatures match the
declarations in toolspec.py.
"""

from typing import Any

try:
    from google.adk.tools import ToolContext
except Exception:  # ADK not installed (unit tests)
    ToolContext = Any  # type: ignore

from . import engine


def _sid(tool_context) -> str:
    sid = None
    try:
        sid = tool_context.state.get("session_id")
    except Exception:
        pass
    if not sid:
        raise RuntimeError("No session bound to this tool call")
    return sid


def create_blood_request(age: int, group: str, component: str, units: int, hospital: str, reason: str,
                         deadline: str, tool_context: ToolContext) -> dict:
    """Create a DRAFT blood request. Nothing is reserved; hospital staff must verify it.

    Args:
        age: Patient age in years.
        group: Prescribed ABO and Rh group, e.g. 'B-'. Never guess the Rh factor.
        component: PRBC, WHOLE_BLOOD, PLATELETS, FFP or CRYO.
        units: Prescribed number of units.
        hospital: Receiving hospital and branch, or an id like H-01.
        reason: Clinical reason in a few words.
        deadline: Exact date and time in ISO 8601 with timezone.
    """
    return engine.create_blood_request(_sid(tool_context), age, group, component, units, hospital, reason, deadline)


def get_request_status(rid: str, tool_context: ToolContext) -> dict:
    """Authorised read of a request's state, coverage, actions and escalations.

    Args:
        rid: Request id.
    """
    return engine.get_request_status(_sid(tool_context), rid)


def search_inventory(rid: str, tool_context: ToolContext) -> dict:
    """Search approved (simulated) stock for the request.

    Args:
        rid: Request id.
    """
    return engine.search_inventory(_sid(tool_context), rid)


def find_eligible_donors(rid: str, radius: int, tool_context: ToolContext) -> dict:
    """List potential consenting donors within a radius band (5, 15, 30, 50 or 100 km).

    Args:
        rid: Request id.
        radius: Radius in km.
    """
    return engine.find_eligible_donors(_sid(tool_context), rid, radius)


def prepare_reservation(rid: str, ids: list[str], tool_context: ToolContext) -> dict:
    """PROPOSAL ONLY: prepare a reservation of specific unit ids. Nothing is reserved.

    Args:
        rid: Request id.
        ids: Unit ids from search_inventory 'confirmable'.
    """
    return engine.prepare_reservation(_sid(tool_context), rid, ids)


def prepare_donor_outreach(rid: str, ids: list[str], tool_context: ToolContext) -> dict:
    """PROPOSAL ONLY: prepare invitations to a bounded batch of donors. No donor is contacted.

    Args:
        rid: Request id.
        ids: Donor ids from find_eligible_donors, at most 5.
    """
    return engine.prepare_donor_outreach(_sid(tool_context), rid, ids)


def execute_confirmed_action(aid: str, tool_context: ToolContext) -> dict:
    """Execute an action only after the user confirmed it through the confirmation service.

    Args:
        aid: Action id from a prepare_* result.
    """
    return engine.execute_confirmed_action(_sid(tool_context), aid)


def replan_procurement(rid: str, tool_context: ToolContext) -> dict:
    """Read-only plan for the remaining gap.

    Args:
        rid: Request id.
    """
    return engine.replan_procurement(_sid(tool_context), rid)


def set_contact_sharing(rid: str, consent: bool, tool_context: ToolContext) -> dict:
    """Record the user's answer to sharing their phone number with donors who also agree.

    Args:
        rid: Request id.
        consent: True only if the user clearly said yes.
    """
    return engine.set_contact_sharing(_sid(tool_context), rid, consent)


def save_language(language: str, tool_context: ToolContext) -> dict:
    """Save the language the user is most comfortable with.

    Args:
        language: Language name in English, e.g. 'Telugu', 'Hindi', 'English'.
    """
    return engine.save_language(_sid(tool_context), language)


TOOL_FUNCS = [create_blood_request, get_request_status, search_inventory, find_eligible_donors,
              prepare_reservation, prepare_donor_outreach, execute_confirmed_action, replan_procurement,
              set_contact_sharing, save_language]


# ------------------------------------------------------------ donor call agent tool

def record_donor_reply(will_donate: bool, share_contact: bool, tool_context: ToolContext) -> dict:
    """Record the donor's answer on this call. The appointment is fixed by the call, not by the model.

    Args:
        will_donate: True only if the donor clearly agreed to come and donate.
        share_contact: True only if the donor clearly agreed to share their phone number with the patient's family.
    """
    apt = tool_context.state.get("appointment_id")
    if not apt:
        return {"status": "error", "error_code": "NO_APPOINTMENT"}
    r = engine.donor_reply(apt, will_donate, share_contact, actor="donor_voice_call")
    if r.get("status") == "ok":
        if engine.NOTIFY_HOOK:                       # tell the requester's live call (set by main.py)
            engine.NOTIFY_HOOK(r["notify_session"], r["notify_text"])
        return {"status": "ok", "state": r["state"],
                "next_step": ("Thank the donor warmly and close the call. If they agreed, tell them the blood centre "
                              "will screen them before donating and that no payment is involved."
                              + (" Tell them the family's contact details are now in their 8Drops app."
                                 if r["connected"] else ""))}
    return r


DONOR_TOOL_FUNCS = [record_donor_reply]
