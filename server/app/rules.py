"""Deterministic validation rules (spec sections 03, 06, 07 and 12).

These run in code, never in the model: the agent must ask the user to
clarify whenever a rule here returns a CLARIFY result. Nothing is ever
inferred from ambiguous input.
"""

import datetime as dt
import re
from zoneinfo import ZoneInfo

from . import config

GROUPS = ("O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+")
COMPONENTS = ("PRBC", "WHOLE_BLOOD", "PLATELETS", "FFP", "CRYO")


class Clarify(Exception):
    """Input is ambiguous or incomplete: the agent must ask the user."""

    def __init__(self, code: str, question: str, **extra):
        super().__init__(question)
        self.code, self.question, self.extra = code, question, extra


# ----------------------------------------------------------------- blood group

_POS = {"+", "+ve", "ve+", "pos", "positive", "-positive", "+positive", "plus", "rh+", "rhpositive"}
_NEG = {"-", "-ve", "ve-", "neg", "negative", "-negative", "minus", "rh-", "rhnegative"}


def parse_group(text: str) -> str:
    """Return 'B-' etc. Raise Clarify for 'positive' without ABO or 'O' without Rh."""
    raw = (text or "").strip().lower().replace("−", "-").replace(" group", "")
    compact = raw.replace(" ", "")
    if compact.upper() in GROUPS:
        return compact.upper()
    if compact in _POS or compact in _NEG:
        raise Clarify("CLARIFY_ABO", "Which blood group: A, B, AB or O?")
    m = re.match(r"^(ab|a|b|o)(.*)$", compact)
    if not m:
        raise Clarify("CLARIFY_GROUP", "Please say the blood group again, for example 'B negative'.")
    letter, sign = m.group(1).upper(), m.group(2)
    if sign == "":
        raise Clarify("CLARIFY_RH", f"Is that {letter} positive or {letter} negative?")
    if sign in _POS:
        return letter + "+"
    if sign in _NEG:
        return letter + "-"
    raise Clarify("CLARIFY_GROUP", "Please say the blood group again, for example 'B negative'.")


def spoken_group(g: str) -> str:
    return g[:-1] + (" negative" if g.endswith("-") else " positive")


# ------------------------------------------------------------------ component

_COMPONENT_ALIASES = {
    "prbc": "PRBC", "packed red cells": "PRBC", "packed cells": "PRBC", "red cells": "PRBC",
    "rbc": "PRBC", "pcv": "PRBC", "whole blood": "WHOLE_BLOOD", "whole_blood": "WHOLE_BLOOD",
    "platelets": "PLATELETS", "platelet": "PLATELETS", "rdp": "PLATELETS", "sdp": "PLATELETS",
    "ffp": "FFP", "plasma": "FFP", "fresh frozen plasma": "FFP",
    "cryo": "CRYO", "cryoprecipitate": "CRYO",
}


def parse_component(text: str) -> str:
    t = (text or "").strip().lower().replace("-", " ")
    if t.upper() in COMPONENTS:
        return t.upper()
    if t in _COMPONENT_ALIASES:
        return _COMPONENT_ALIASES[t]
    # 'blood', 'bottles', 'units' etc. do not say which component.
    raise Clarify("CLARIFY_COMPONENT",
                  "Which component is prescribed: packed red cells, whole blood, platelets, plasma or cryo?")


# ------------------------------------------------------------------- quantity

def parse_units(units) -> int:
    try:
        n = int(units)
    except (TypeError, ValueError):
        raise Clarify("CLARIFY_QUANTITY", "How many units are prescribed?")
    if not 1 <= n <= 20:
        raise Clarify("CLARIFY_QUANTITY", "How many units are prescribed? Please check the prescription.")
    return n


def parse_age(age) -> int:
    try:
        n = int(age)
    except (TypeError, ValueError):
        raise Clarify("CLARIFY_AGE", "What is the patient's age?")
    if not 0 <= n <= 120:
        raise Clarify("CLARIFY_AGE", "What is the patient's age?")
    return n


# ------------------------------------------------------------------- deadline

_RELATIVE = re.compile(
    r"\b(today|tomorrow|tonight|morning|evening|asap|now|soon|kal|aaj|abhi|parso|repu|ivala|eeroju|ippude|"
    r"ellundi|subah|shaam|raat)\b", re.I)


def now_local() -> dt.datetime:
    return dt.datetime.now(ZoneInfo(config.LOCAL_TZ))


def parse_deadline(text: str) -> dt.datetime:
    """Return an aware UTC datetime. Relative words or missing time -> Clarify.

    The model is told the current local time and must turn 'tomorrow 8 AM'
    into an exact ISO 8601 value, then read it back for the user to confirm.
    """
    t = (text or "").strip()
    ctx = {"current_local_time": now_local().isoformat(timespec="minutes")}
    if not t or _RELATIVE.search(t):
        raise Clarify("CLARIFY_DEADLINE", "Please give the exact date and time the blood is needed.", **ctx)
    try:
        d = dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        raise Clarify("CLARIFY_DEADLINE",
                      "Please give the exact date and time, for example 2026-12-06T08:00+05:30.", **ctx)
    if len(t) <= 10:  # date only, no time
        raise Clarify("CLARIFY_DEADLINE", "What time on that date is the blood needed?", **ctx)
    if d.tzinfo is None:
        d = d.replace(tzinfo=ZoneInfo(config.LOCAL_TZ))
    d = d.astimezone(dt.timezone.utc)
    if d < dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5):
        raise Clarify("CLARIFY_DEADLINE", "That time has already passed. When is the blood needed?", **ctx)
    return d


def to_local_str(d_utc_iso: str) -> str:
    d = dt.datetime.fromisoformat(d_utc_iso).astimezone(ZoneInfo(config.LOCAL_TZ))
    return d.strftime("%d %b %Y, %I:%M %p IST") if config.LOCAL_TZ == "Asia/Kolkata" else d.isoformat()


# ---------------------------------------------------------- compatibility rules
#
# Spec section 07: compatibility is component-specific and the AI never
# substitutes. By default only an exact ABO/Rh match is offered. Compatible
# alternatives are offered only if hospital staff authorised them when
# verifying the request (allow_alternatives).

_RBC_COMPATIBLE = {
    "O-": ["O-"], "O+": ["O+", "O-"], "A-": ["A-", "O-"], "A+": ["A+", "A-", "O+", "O-"],
    "B-": ["B-", "O-"], "B+": ["B+", "B-", "O+", "O-"],
    "AB-": ["AB-", "A-", "B-", "O-"], "AB+": ["AB+", "AB-", "A+", "A-", "B+", "B-", "O+", "O-"],
}
_PLASMA_ABO = {"O": ["O", "A", "B", "AB"], "A": ["A", "AB"], "B": ["B", "AB"], "AB": ["AB"]}


def supply_groups(recipient: str, component: str, allow_alternatives: bool) -> list:
    """Unit groups that may be offered for this request line."""
    if not allow_alternatives:
        return [recipient]
    if component == "PRBC":
        return _RBC_COMPATIBLE[recipient]
    if component == "FFP":
        abo = recipient[:-1]
        return [g for g in GROUPS if g[:-1] in _PLASMA_ABO[abo]]
    return [recipient]  # whole blood, platelets, cryo: exact match in this prototype


def donor_groups(recipient: str, component: str, allow_alternatives: bool) -> list:
    """Donor groups to invite. Donations are collected as whole blood and processed."""
    return supply_groups(recipient, "PRBC" if component in ("PRBC", "WHOLE_BLOOD") else component,
                         allow_alternatives and component != "WHOLE_BLOOD")


def preliminary_donor_eligibility(donor: dict, today: dt.date) -> tuple:
    """(eligible, reason). Preliminary only; final decision is the blood centre's."""
    r = config.ELIGIBILITY_RULES
    if not donor["verified_group"]:
        return False, "group not verified"
    if not donor["consent_contact"] or donor["consent_withdrawn_at"]:
        return False, "no consent"
    if not donor["available"]:
        return False, "marked unavailable"
    if donor["deferred_until"] and dt.date.fromisoformat(donor["deferred_until"]) > today:
        return False, "deferred"
    if not r["min_age"] <= donor["age"] <= r["max_age"]:
        return False, "age outside preliminary range"
    if not donor["last_donation_date"]:
        return False, "donation history unknown: verify first"
    days = (today - dt.date.fromisoformat(donor["last_donation_date"])).days
    if days < r["min_days_since_whole_blood"]:
        return False, "donated recently"
    return True, "preliminarily eligible"
