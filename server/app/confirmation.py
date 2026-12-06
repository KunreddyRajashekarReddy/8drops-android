"""Trusted confirmation service (spec section 08).

The agent never decides whether the user confirmed. Confirmation audio is
captured separately (push-to-talk), transcribed here by a separate model
call, and checked in code against the server-side challenge:

  "confirm reserve four seven"   (exact action word + exact code; outreach uses "confirm donors ...")

Rejected: silence, a casual "yes", any negation, a wrong or extra code
digit, the wrong action word. Session binding, single use, expiry and the
request version are checked in engine.record_confirmation.

Limitations (prototype): English challenge only; transcription is not
speaker authentication, so a bystander repeating the phrase is not detected.
Production needs trusted capture, replay/echo resistance and human fallback.
"""

import io
import re
import wave

from . import config

CODE_WORDS = {"2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight",
              "9": "nine", "0": "zero", "1": "one"}
_WORD_TO_DIGIT = {w: d for d, w in CODE_WORDS.items()}
# Common recogniser spellings of spoken digits.
_HOMOPHONES = {"to": "2", "too": "2", "for": "4", "fore": "4", "ate": "8", "free": "3", "tree": "3",
               "sex": "6", "nein": "9", "won": "1"}

NEGATIONS = {"no", "not", "don't", "dont", "do not", "cancel", "stop", "wait", "never", "nahi", "nahin", "mat",
             "vaddu", "kaadu", "ledu", "nope"}
CASUAL_YES = {"yes", "yeah", "yep", "ok", "okay", "sure", "haan", "avunu", "sare", "go", "ahead", "do", "it"}
ACTION_WORDS = {"reserve": {"reserve", "reserved", "reservation", "reserves"},
                "outreach": {"outreach", "outreached", "donors", "donor", "invite", "invites"}}
SPOKEN_ACTION = {"reserve": "reserve", "outreach": "donors"}


def spoken_challenge(kind: str, code: str) -> str:
    return f"confirm {SPOKEN_ACTION[kind]} " + " ".join(CODE_WORDS[c] for c in code)


def looks_like_attempt(transcript: str) -> bool:
    """True if an utterance is plausibly an attempt to confirm (used for inline confirmation)."""
    toks = _tokens(transcript)
    return any(t in CONFIRM_WORDS for t in toks) or any(t.isdigit() or t in _WORD_TO_DIGIT for t in toks)


def is_casual_yes(transcript: str) -> bool:
    toks = _tokens(transcript)
    return bool(toks) and len(toks) <= 6 and bool(set(toks) & CASUAL_YES)


def is_negation(transcript: str) -> bool:
    joined = " " + " ".join(_tokens(transcript)) + " "
    return any(f" {n} " in joined for n in NEGATIONS)
CONFIRM_WORDS = {"confirm", "confirmed", "confirming"}


def _tokens(text: str) -> list:
    t = (text or "").lower().replace("’", "'").replace("out reach", "outreach").replace("-", " ")
    t = re.sub(r"[^\w\s']", " ", t)
    return t.split()


def validate_transcript(transcript: str, kind: str, code: str) -> str:
    """Return ACCEPT or a REJECT_* reason. Pure function: no I/O."""
    toks = _tokens(transcript)
    if not toks:
        return "REJECT_SILENCE"
    joined = " " + " ".join(toks) + " "
    if any(f" {n} " in joined for n in NEGATIONS):
        return "REJECT_NEGATION"
    digits = []
    for i, tk in enumerate(toks):
        if tk.isdigit():
            digits.extend(tk)
        elif tk in _WORD_TO_DIGIT:
            digits.append(_WORD_TO_DIGIT[tk])
        elif tk in _HOMOPHONES:
            neighbours = toks[max(0, i - 1):i] + toks[i + 1:i + 2]
            if any(n.isdigit() or n in _WORD_TO_DIGIT for n in neighbours):
                digits.append(_HOMOPHONES[tk])
    has_confirm = any(t in CONFIRM_WORDS for t in toks)
    other_kind = "outreach" if kind == "reserve" else "reserve"
    if any(t in ACTION_WORDS[other_kind] for t in toks):
        return "REJECT_WRONG_ACTION"
    has_action = any(t in ACTION_WORDS[kind] for t in toks)
    if not has_confirm or not has_action:
        if not digits and set(toks) & CASUAL_YES:
            return "REJECT_CASUAL_YES"
        return "REJECT_INCOMPLETE_PHRASE"
    if not digits:
        return "REJECT_MISSING_CODE"
    if "".join(digits) != code:
        return "REJECT_WRONG_CODE"
    return "ACCEPT"


# ----------------------------------------------------------------- transcription

def pcm16_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


_PROMPT = ("Transcribe this short audio clip exactly as spoken, in English letters. Write numbers as words "
           "(for example 'four seven two'). Do not correct, complete, translate or summarise. If nothing is "
           "said, return an empty string. Return only the transcript.")


async def transcribe(audio: bytes, mime_type: str = "audio/wav") -> str:
    """Separate model call, independent of the Live voice agent."""
    from google import genai
    from google.genai import types

    client = genai.Client()
    resp = await client.aio.models.generate_content(
        model=config.TRANSCRIPTION_MODEL,
        contents=[types.Part.from_bytes(data=audio, mime_type=mime_type), _PROMPT],
    )
    return (resp.text or "").strip()
