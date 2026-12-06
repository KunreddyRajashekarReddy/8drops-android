"""Configuration. Every value can be overridden with an environment variable."""

import os


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


# --- Models (verify the IDs in your console before the demo) ---------------
# Live voice agent. gemini-3.8-live is documented as GA for ADK on both the
# Gemini API and Vertex AI. Google's "latest models" page also lists gemini-4-live.
LIVE_MODEL = os.getenv("LIVE_MODEL", "gemini-3.8-live")
# Model used by the separate confirmation service to transcribe the
# push-to-talk confirmation audio (standard generate_content with audio input).
TRANSCRIPTION_MODEL = os.getenv("TRANSCRIPTION_MODEL", "gemini-3.8-flash")

# --- Storage ---------------------------------------------------------------
DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "8drops.db"))

# --- Demo access -----------------------------------------------------------
# Demo endpoints and the confirmation service require this header value
# (x-demo-token). Change it if you expose the server beyond your own machine.
DEMO_TOKEN = os.getenv("DEMO_TOKEN", "demo-8drops")
LOCAL_TZ = os.getenv("LOCAL_TZ", "Asia/Kolkata")

# --- Spoken authorization --------------------------------------------------
CHALLENGE_TTL_S = _int("CHALLENGE_TTL_S", 90)          # spec: 90-second challenge
EXECUTE_WINDOW_S = _int("EXECUTE_WINDOW_S", 120)        # confirmed action must run within this
MAX_CONFIRM_ATTEMPTS = _int("MAX_CONFIRM_ATTEMPTS", 3)
CODE_DIGITS = _int("CODE_DIGITS", 2)                    # "confirm reserve four seven"
# Confirm by saying the code in the normal conversation (checked by the server from the
# user's own speech transcript, never by the agent). The hold-to-confirm button still works.
INLINE_CONFIRM = os.getenv("INLINE_CONFIRM", "true").lower() == "true"

# --- Verification ----------------------------------------------------------
# Prototype: requests are verified automatically (simulates a digital requisition /
# hospital-system check) so no staff click is needed. Production: hospital verification.
AUTO_VERIFY = os.getenv("AUTO_VERIFY", "true").lower() == "true"

# --- Procurement -----------------------------------------------------------
DONOR_RADIUS_BANDS_KM = [5, 15, 30, 50, 100]             # spec section 06
OUTREACH_BATCH_MAX = _int("OUTREACH_BATCH_MAX", 5)
DONOR_RESPONSE_WINDOW_S = _int("DONOR_RESPONSE_WINDOW_S", 600)   # demo value; minutes/hours in reality
STOCK_FRESH_MIN = _int("STOCK_FRESH_MIN", 360)          # stock older than this is provisional only
ESCALATE_WITHIN_MIN = _int("ESCALATE_WITHIN_MIN", 180)  # escalate if deadline this close and gap open
TRAVEL_KMPH = _int("TRAVEL_KMPH", 25)                   # rough city speed for travel-time ranking

# --- Preliminary donor eligibility rules (PLACEHOLDERS) --------------------
# Versioned so every match records which rules were used. Replace with the
# current national guidelines (NBTC) reviewed by qualified staff before any
# pilot. Final eligibility is always decided by authorised blood centre staff.
ELIGIBILITY_RULES = {
    "version": "demo-v1-placeholder",
    "min_age": 18,
    "max_age": 65,
    "min_days_since_whole_blood": 90,
}

# --- Live voice activity detection (tuned for noisy corridors) ---------------
# LOW start sensitivity makes background chatter less likely to start a turn.
VAD_START_SENSITIVITY = os.getenv("VAD_START_SENSITIVITY", "LOW")    # LOW or HIGH
VAD_END_SENSITIVITY = os.getenv("VAD_END_SENSITIVITY", "LOW")        # LOW or HIGH
VAD_PREFIX_PADDING_MS = _int("VAD_PREFIX_PADDING_MS", 200)
VAD_SILENCE_DURATION_MS = _int("VAD_SILENCE_DURATION_MS", 700)


# --- v4 -----------------------------------------------------------------------
SEED_NETWORK = os.getenv("SEED_NETWORK", "true").lower() == "true"   # larger partner network in demo data
AUTO_HOLD = os.getenv("AUTO_HOLD", "true").lower() == "true"         # block best units as soon as a request is complete
HOLD_TTL_S = _int("HOLD_TTL_S", 900)                                # network block lasts 15 min unless allocated
CITY_LAT, CITY_LON = 17.3850, 78.4867                               # default location for hospitals outside the network
