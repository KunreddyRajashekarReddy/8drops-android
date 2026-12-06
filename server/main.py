"""8Drops prototype server (FastAPI).

  Browser voice UI  <->  /ws/{call_id}  <->  ADK Runner.run_live()  <->  Gemini Live (native audio)
  Confirm button    ->   POST /confirm/{aid}  ->  separate transcription + deterministic check
  Demo / staff      ->   POST /demo/...        (simulated hospital, facility and donor events)
  Testing           ->   POST /tool, POST /voice, GET /state, /docs

Run:   python -m uvicorn main:app --host 127.0.0.1 --port 8000
Then:  http://127.0.0.1:8000  (voice UI)   or   http://127.0.0.1:8000/docs  (API)
"""

import asyncio
import base64
import json
import os
import time
import uuid
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()  # read .env before the app modules read their settings

from fastapi import Body, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from app import config, db, engine, seed  # noqa: E402
from app.confirmation import (is_casual_yes, is_negation, looks_like_attempt, pcm16_to_wav,  # noqa: E402
                              spoken_challenge, transcribe)
from app.toolspec import TOOLS  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_USER = "demo-user"

LIVE_QUEUES: dict[str, set] = {}      # actor session id -> open LiveRequestQueues
LATENCIES_MS: list[int] = []
_runner = None


_donor_runner = None


def get_runner():
    """Create the ADK runners lazily, so /tool, /confirm/.../text and tests work without ADK/keys."""
    global _runner, _donor_runner
    if _runner is None:
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService

        from app.agent import donor_agent, root_agent
        svc = InMemorySessionService()
        _runner = Runner(app_name="eightdrops", agent=root_agent, session_service=svc)
        _donor_runner = Runner(app_name="eightdrops_donor", agent=donor_agent, session_service=svc)
    return _runner


def get_donor_runner():
    get_runner()
    return _donor_runner


def run_config():
    from google.adk.agents.run_config import RunConfig, StreamingMode
    from google.genai import types
    return RunConfig(
        streaming_mode=StreamingMode.BIDI,
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=False,
                start_of_speech_sensitivity=getattr(types.StartSensitivity,
                                                    f"START_SENSITIVITY_{config.VAD_START_SENSITIVITY}"),
                end_of_speech_sensitivity=getattr(types.EndSensitivity,
                                                  f"END_SENSITIVITY_{config.VAD_END_SENSITIVITY}"),
                prefix_padding_ms=config.VAD_PREFIX_PADDING_MS,
                silence_duration_ms=config.VAD_SILENCE_DURATION_MS,
            )),
    )


def notify_agent(actor: str, text: str) -> int:
    """Send a [SYSTEM] message to every live voice call of this actor."""
    from google.genai import types
    sent = 0
    for q in list(LIVE_QUEUES.get(actor, ())):
        q.send_content(types.Content(role="user", parts=[types.Part(text="[SYSTEM] " + text)]))
        sent += 1
    return sent


MAIN_LOOP = None


def notify_threadsafe(actor: str, text: str) -> None:
    """Engine hook: may be called from a worker thread (ADK tools) or the event loop."""
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if MAIN_LOOP is None or running is MAIN_LOOP:
        notify_agent(actor, text)
    else:
        MAIN_LOOP.call_soon_threadsafe(notify_agent, actor, text)


async def monitor_loop():
    while True:
        await asyncio.sleep(5)
        try:
            for actor, text in engine.monitor_tick():
                notify_agent(actor, text)
        except Exception as e:  # keep monitoring
            print("monitor error:", repr(e))


@asynccontextmanager
async def lifespan(_app):
    if not os.path.exists(config.DB_PATH):
        seed.reset()
    else:
        with db.read() as con:
            db.init_schema(con)
    try:
        engine.ensure_session(DEFAULT_USER)
    except Exception as e:  # database left by an older version (different columns): rebuild demo data
        print(f"Old or incompatible demo database ({e!r}); reloading synthetic demo data.")
        seed.reset()
        engine.ensure_session(DEFAULT_USER)
    global MAIN_LOOP
    MAIN_LOOP = asyncio.get_running_loop()
    engine.NOTIFY_HOOK = notify_threadsafe
    task = asyncio.create_task(monitor_loop())
    yield
    task.cancel()


app = FastAPI(title="8Drops API (demo network, synthetic data)", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")


def check_token(token: str | None) -> None:
    if token != config.DEMO_TOKEN:
        raise HTTPException(401, "Missing or wrong x-demo-token header")


TOOL_TABLE = {
    "create_blood_request": engine.create_blood_request,
    "get_request_status": engine.get_request_status,
    "search_inventory": engine.search_inventory,
    "find_eligible_donors": engine.find_eligible_donors,
    "prepare_reservation": engine.prepare_reservation,
    "prepare_donor_outreach": engine.prepare_donor_outreach,
    "execute_confirmed_action": engine.execute_confirmed_action,
    "replan_procurement": engine.replan_procurement,
    "set_contact_sharing": engine.set_contact_sharing,
    "save_language": engine.save_language,
}


# ------------------------------------------------------------------ pages

@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(os.path.join(HERE, "static", "index.html"))


@app.get("/config", tags=["info"])
async def public_config():
    """Non-secret settings the UI needs."""
    return {"live_model": config.LIVE_MODEL, "transcription_model": config.TRANSCRIPTION_MODEL,
            "challenge_ttl_s": config.CHALLENGE_TTL_S, "default_user": DEFAULT_USER,
            "api_key_set": bool(os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
                                or os.getenv("GOOGLE_GENAI_USE_VERTEXAI"))}


@app.get("/toolspec", tags=["info"])
async def toolspec():
    """The eight function declarations given to the Live model."""
    return TOOLS


@app.get("/state", tags=["info"])
async def state(x_session_id: str = Header(DEFAULT_USER)):
    snap = engine.snapshot(x_session_id)
    with db.read() as con:
        prof = con.execute("SELECT contact_name, contact_phone FROM sessions WHERE id=?", (x_session_id,)).fetchone()
    snap["profile"] = dict(prof) if prof else None
    lat = sorted(LATENCIES_MS)
    snap["latency_ms"] = {"count": len(lat), "median": lat[len(lat) // 2] if lat else None,
                          "last": LATENCIES_MS[-1] if LATENCIES_MS else None}
    return snap


# ------------------------------------------------------------------ tools

@app.post("/tool", tags=["agent tools"])
async def call_tool(payload: dict = Body(..., examples=[{
        "name": "create_blood_request",
        "args": {"age": 34, "group": "B-", "component": "PRBC", "units": 4, "hospital": "H-03",
                 "reason": "planned surgery", "deadline": "2026-12-06T08:00+05:30"}}]),
        x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    """Call one of the eight agent tools directly, exactly as the voice agent would."""
    check_token(x_demo_token)
    fn = TOOL_TABLE.get(payload.get("name"))
    if fn is None:
        raise HTTPException(404, f"Unknown tool. Use one of {list(TOOL_TABLE)}")
    engine.ensure_session(x_session_id)
    try:
        return fn(x_session_id, **(payload.get("args") or {}))
    except TypeError as e:
        raise HTTPException(422, f"Bad arguments: {e}")


# ------------------------------------------------------------ confirmation

async def _read_audio(request: Request) -> bytes:
    data = await request.body()
    if not data:
        raise HTTPException(400, "Empty audio body")
    return data if data[:4] == b"RIFF" else pcm16_to_wav(data)  # raw PCM16 mono 16 kHz -> WAV


def _after_confirmation(aid: str, actor: str, result: dict) -> dict:
    if result.get("status") == "confirmed":
        n = notify_agent(actor, f"The user confirmed action {aid} through the confirmation service. "
                                f"Call execute_confirmed_action with aid {aid} now and report the result.")
        result["agent_notified"] = bool(n)
        if not n:
            result["next_step"] = ("No live voice call is open: call the tool execute_confirmed_action "
                                   f"with aid {aid} via POST /tool.")
    return result


@app.post("/confirm/{aid}", tags=["confirmation"])
async def confirm_voice(aid: str, request: Request, x_session_id: str = Header(DEFAULT_USER),
                        x_demo_token: str | None = Header(None)):
    """Separate push-to-talk confirmation audio (WAV, or raw PCM16 mono 16 kHz).

    Transcribed by a separate model call and checked in code against the challenge.
    """
    check_token(x_demo_token)
    wav = await _read_audio(request)
    try:
        transcript = await transcribe(wav, "audio/wav")
    except Exception as e:
        raise HTTPException(502, f"Transcription failed: {e!r}")
    result = engine.record_confirmation(aid, x_session_id, transcript, "voice")
    result["transcript"] = transcript
    return _after_confirmation(aid, x_session_id, result)


@app.post("/confirm/{aid}/text", tags=["confirmation"])
async def confirm_text(aid: str, payload: dict = Body(..., examples=[{"text": "confirm reserve four seven two"}]),
                       x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    """Typed fallback (testing / accessibility). Same checks; recorded as channel 'text'."""
    check_token(x_demo_token)
    result = engine.record_confirmation(aid, x_session_id, payload.get("text", ""), "text")
    return _after_confirmation(aid, x_session_id, result)


# ------------------------------------------------------------ profile, donors, direct connect

@app.get("/profile", tags=["profile"])
async def get_profile(x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    check_token(x_demo_token)
    return engine.get_profile(x_session_id)


@app.post("/profile", tags=["profile"])
async def set_profile(payload: dict = Body(..., examples=[{
        "name": "Rajesh K", "phone": "+91-90000-00001", "email": "", "city": "Hyderabad", "age": 34,
        "gender": "", "blood_group": "B+", "emergency_contact": "", "language": "Telugu",
        "is_donor": True, "group_confirmed": True, "last_donation_date": "2026-05-01"}]),
        x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    """Personal info. Name and phone form the contact card shared with a donor only when both agree.
    is_donor + blood_group registers this person as a donor."""
    check_token(x_demo_token)
    return engine.set_full_profile(x_session_id, payload)


@app.get("/requests", tags=["dashboard"])
async def my_requests(x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    check_token(x_demo_token)
    return engine.requests_list(x_session_id)


@app.get("/requests/{rid}", tags=["dashboard"])
async def my_request(rid: str, x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    check_token(x_demo_token)
    return engine.request_detail(x_session_id, rid)


@app.post("/requests/{rid}/cancel", tags=["dashboard"])
async def cancel_my_request(rid: str, x_session_id: str = Header(DEFAULT_USER),
                            x_demo_token: str | None = Header(None)):
    check_token(x_demo_token)
    r = engine.cancel_request(x_session_id, rid)
    if r.get("status") == "ok":
        notify_agent(x_session_id, f"The user cancelled request {rid} in the app. Blocked units were released.")
    return r


@app.get("/network", tags=["dashboard"])
async def network():
    """Connected partner blood centres and hospitals with live available stock."""
    return engine.network_summary()


@app.get("/me/donor", tags=["profile"])
async def my_donor(x_session_id: str = Header(DEFAULT_USER), x_demo_token: str | None = Header(None)):
    """If this user registered as a donor: their invitations and shared contacts."""
    check_token(x_demo_token)
    did = engine.get_profile(x_session_id).get("donor_id")
    if not did:
        return {"donor_id": None, "appointments": [], "contacts": [], "invitations": []}
    v = engine.donor_view(did)
    v["invitations"] = [i for i in engine.invitations() if i["donor_id"] == did]
    return v


@app.get("/donor/invitations", tags=["direct connect"])
async def donor_invitations():
    """Open donor invitations (the simulated donor phones that can 'ring')."""
    return engine.invitations()


@app.get("/donor/{donor_id}", tags=["direct connect"])
async def donor_home(donor_id: str, x_demo_token: str | None = Header(None)):
    """What a donor's app shows: their invitations and contacts shared with them."""
    check_token(x_demo_token)
    return engine.donor_view(donor_id)


@app.post("/donor/reply/{appointment_id}", tags=["direct connect"])
async def donor_reply(appointment_id: str, will_donate: bool = True, share_contact: bool = True,
                      x_demo_token: str | None = Header(None)):
    """Donor answers from the app (or a demo button) instead of a voice call."""
    check_token(x_demo_token)
    r = engine.donor_reply(appointment_id, will_donate, share_contact, actor="donor_app")
    if r.get("status") == "ok":
        notify_agent(r["notify_session"], r["notify_text"])
    return r


# ------------------------------------------------------------ demo events

@app.post("/demo/reset", tags=["demo"])
async def demo_reset(x_demo_token: str | None = Header(None)):
    """Reload the synthetic seed data (do this right before a demo)."""
    check_token(x_demo_token)
    seed.reset()
    engine.ensure_session(DEFAULT_USER)
    LATENCIES_MS.clear()
    return {"status": "ok"}


@app.post("/demo/verify/{rid}", tags=["demo"])
async def demo_verify(rid: str, allow_alternatives: bool = False, x_session_id: str = Header(DEFAULT_USER),
                      x_demo_token: str | None = Header(None)):
    """Hospital staff verify the prescription (simulated)."""
    check_token(x_demo_token)
    r = engine.verify_request(rid, allow_alternatives)
    if r.get("status") == "ok":
        notify_agent(x_session_id, f"Hospital staff verified request {rid}. Tell the user and offer to reserve.")
    return r


@app.post("/demo/external/{rid}", tags=["demo"])
async def demo_external(rid: str, ref: str = "EXT1", units: int = 1, x_demo_token: str | None = Header(None)):
    """Report blood arranged elsewhere (pending until verified)."""
    check_token(x_demo_token)
    return engine.report_external(rid, ref, units)


@app.post("/demo/external-verify/{ext_id}", tags=["demo"])
async def demo_external_verify(ext_id: str, verified: bool = True, x_session_id: str = Header(DEFAULT_USER),
                               x_demo_token: str | None = Header(None)):
    check_token(x_demo_token)
    r = engine.set_external(ext_id, verified)
    if r.get("status") == "ok":
        notify_agent(x_session_id, f"External arrangement {ext_id} was {'verified' if verified else 'rejected'}. "
                                   f"Outstanding units now {r['outstanding']}. Tell the user.")
    return r


@app.post("/demo/unit/{unit_id}/{event}", tags=["demo"])
async def demo_unit(unit_id: str, event: str, x_session_id: str = Header(DEFAULT_USER),
                    x_demo_token: str | None = Header(None)):
    """event = crossmatch-fail | recall | confirm-stock | tested"""
    check_token(x_demo_token)
    fns = {"crossmatch-fail": engine.crossmatch_fail, "recall": engine.recall_unit,
           "confirm-stock": engine.confirm_stock, "tested": engine.mark_tested}
    if event not in fns:
        raise HTTPException(404, f"event must be one of {list(fns)}")
    r = fns[event](unit_id)
    if r.get("status") == "ok" and r.get("affected_request"):
        notify_agent(x_session_id, f"Unit {unit_id} event: {event}. Request {r['affected_request']} now has "
                                   f"{r['outstanding']} unit(s) outstanding. Tell the user and call replan_procurement.")
    return r


@app.post("/demo/appointment/{appointment_id}/{new_state}", tags=["demo"])
async def demo_appointment(appointment_id: str, new_state: str, x_session_id: str = Header(DEFAULT_USER),
                           x_demo_token: str | None = Header(None)):
    """Donor response: accepted | scheduled | screened | collected | deferred | cancelled | no_show"""
    check_token(x_demo_token)
    r = engine.donor_respond(appointment_id, new_state)
    if r.get("status") == "ok":
        notify_agent(x_session_id, f"Donor appointment {appointment_id} is now {r['state']}. Tell the user briefly.")
    return r


@app.post("/demo/donor/{donor_id}/withdraw-consent", tags=["demo"])
async def demo_withdraw(donor_id: str, x_demo_token: str | None = Header(None)):
    check_token(x_demo_token)
    return engine.withdraw_consent(donor_id)


# ------------------------------------------------------------ live voice

def _jsonable(x):
    return json.loads(json.dumps(x, default=str))


async def handle_user_utterance(actor: str, cs: dict, text: str, emit) -> None:
    """Natural inline confirmation: check the caller's OWN finished utterance against the open challenge.

    The agent never decides. Only utterances after the agent finished reading the challenge count
    ("armed"), and the browser/app stops sending the mic while agent audio plays, so the agent's own
    voice reading the code is not mistaken for the user.
    """
    aid = cs.get("pending")
    if not (config.INLINE_CONFIRM and aid and cs.get("armed") and text.strip()):
        return
    p = engine.open_proposal(actor)
    if p is None or p["id"] != aid:
        cs["pending"] = None
        return
    phrase = spoken_challenge(p["kind"], p["challenge_code"])
    if is_negation(text):
        engine.cancel_proposal(aid, actor, f"user said: {text}")
        cs["pending"] = None
        await emit({"type": "confirm_result", "aid": aid, "status": "cancelled", "heard": text})
        notify_agent(actor, f"The caller declined action {aid} (they said: \"{text}\"). Nothing was done. "
                            "Acknowledge and ask what they would like instead.")
        return
    if looks_like_attempt(text):
        r = engine.record_confirmation(aid, actor, text, "voice_inline")
        await emit({"type": "confirm_result", "aid": aid, "heard": text, **r})
        if r.get("status") == "confirmed":
            cs["pending"] = None
            notify_agent(actor, f"The caller said the correct code; action {aid} is confirmed. Call "
                                f"execute_confirmed_action with aid {aid} now and report the result.")
        elif r.get("attempts_left", 1) > 0:
            notify_agent(actor, f"The code did not match ({r.get('reason')}); nothing was done. Ask the caller "
                                f"to say exactly: \"{phrase}\".")
        else:
            cs["pending"] = None
            notify_agent(actor, f"Too many wrong codes; action {aid} was closed and nothing was done. "
                                "Offer to prepare it again.")
        return
    if is_casual_yes(text):
        notify_agent(actor, f"The caller said \"{text}\". That is not an approval on its own. Kindly ask them "
                            f"to say: \"{phrase}\".")


async def _pump_events(runner, actor, call_id, queue, emit, timing, stop_on_turn=False, role="requester"):
    """Read ADK live events and pass them on. Returns when the stream ends (or one turn, for /voice)."""
    cs = {"pending": None, "armed": False}
    async for event in runner.run_live(user_id=actor, session_id=call_id, live_request_queue=queue,
                                       run_config=run_config()):
        it = getattr(event, "input_transcription", None)
        if it is not None and it.text:
            finished = bool(getattr(it, "finished", False))
            # ADK sends partial pieces, then one finished event with the full utterance.
            await emit({"type": "user_caption", "text": it.text, "finished": finished})
            if finished:
                if timing.get("user_end") is None:
                    timing["user_end"] = time.time()
                if role == "requester":
                    await handle_user_utterance(actor, cs, it.text, emit)
        ot = getattr(event, "output_transcription", None)
        if ot is not None and ot.text:
            await emit({"type": "agent_caption", "text": ot.text, "finished": bool(getattr(ot, "finished", False))})
        if getattr(event, "interrupted", False):
            await emit({"type": "interrupted"})
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.inline_data and part.inline_data.data:
                    if timing.get("user_end"):
                        ms = int((time.time() - timing["user_end"]) * 1000)
                        LATENCIES_MS.append(ms)
                        await emit({"type": "latency", "ms": ms})
                        timing["user_end"] = None
                    await emit({"type": "audio", "data": part.inline_data.data})
                if part.function_call:
                    await emit({"type": "tool_call", "name": part.function_call.name,
                                "args": _jsonable(dict(part.function_call.args or {}))})
                if part.function_response:
                    resp = _jsonable(part.function_response.response)
                    await emit({"type": "tool_result", "name": part.function_response.name, "response": resp})
                    if isinstance(resp, dict) and resp.get("challenge_phrase"):
                        cs["pending"], cs["armed"] = resp["aid"], False
                        await emit({"type": "confirm_needed", "aid": resp["aid"], "phrase": resp["challenge_phrase"],
                                    "expires_in_seconds": resp["expires_in_seconds"]})
        if getattr(event, "turn_complete", False):
            if cs["pending"]:
                cs["armed"] = True      # the agent has finished speaking the challenge
            await emit({"type": "turn_complete"})
            if stop_on_turn and timing.get("spoke"):
                return


async def _serve_call(ws: WebSocket, runner, actor: str, call_id: str, state: dict, role: str, first_text=None):
    from google.adk.agents.live_request_queue import LiveRequestQueue
    from google.genai import types

    await runner.session_service.create_session(app_name=runner.app_name, user_id=actor, session_id=call_id,
                                                state=state)
    queue = LiveRequestQueue()
    if role == "requester":
        LIVE_QUEUES.setdefault(actor, set()).add(queue)
    if first_text:
        queue.send_content(types.Content(role="user", parts=[types.Part(text=first_text)]))
    timing = {"user_end": None}

    async def emit(msg):
        if msg["type"] == "audio":
            await ws.send_bytes(msg["data"])
        else:
            await ws.send_text(json.dumps(msg, default=str))

    async def upstream():
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect()
            if msg.get("bytes"):
                queue.send_realtime(types.Blob(mime_type="audio/pcm;rate=16000", data=msg["bytes"]))
            elif msg.get("text"):
                data = json.loads(msg["text"])
                if data.get("type") == "text":
                    queue.send_content(types.Content(role="user", parts=[types.Part(text=data["text"])]))
                elif data.get("type") == "user_speech_end":
                    timing["user_end"] = time.time()   # client-side end-of-speech marker for latency

    try:
        await asyncio.gather(upstream(), _pump_events(runner, actor, call_id, queue, emit, timing, role=role))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        try:
            await ws.send_text(json.dumps({"type": "error", "message": repr(e)}))
        except Exception:
            pass
    finally:
        queue.close()
        LIVE_QUEUES.get(actor, set()).discard(queue)


@app.websocket("/ws/{call_id}")
async def live_ws(ws: WebSocket, call_id: str):
    """Requester voice call. Binary frames: PCM16 mono 16 kHz. Text frames: JSON control messages."""
    await ws.accept()
    actor = ws.query_params.get("user", DEFAULT_USER)
    if ws.query_params.get("token") != config.DEMO_TOKEN:
        await ws.send_text(json.dumps({"type": "error", "message": "wrong demo token"}))
        await ws.close(code=1008)
        return
    engine.ensure_session(actor)
    prof = engine.get_profile(actor)
    lang = (ws.query_params.get("lang") or prof.get("language") or "").strip()
    if lang and lang != prof.get("language"):
        engine.save_language(actor, lang)
    name = (prof.get("name") or "").strip()
    start = ("[SESSION START] " + (f"Caller's name: {name}. " if name else "Caller's name: unknown. ")
             + (f"Preferred language: {lang}. Greet them by name in {lang} and ask how you can help."
                if lang else "Preferred language: unknown. Greet briefly and ask which language they are most "
                             "comfortable with, then call save_language."))
    await _serve_call(ws, get_runner(), actor, call_id, {"session_id": actor}, "requester", start)


@app.websocket("/ws/donor/{call_id}")
async def donor_ws(ws: WebSocket, call_id: str):
    """Simulated outbound call to an invited donor (?appointment=APT-...). The donor answers by voice."""
    await ws.accept()
    if ws.query_params.get("token") != config.DEMO_TOKEN:
        await ws.send_text(json.dumps({"type": "error", "message": "wrong demo token"}))
        await ws.close(code=1008)
        return
    b = engine.donor_briefing(ws.query_params.get("appointment", ""))
    if b is None or b["state"] != "invited":
        await ws.send_text(json.dumps({"type": "error", "message": "no open invitation for that appointment"}))
        await ws.close()
        return
    briefing = (f"[CALL BRIEFING] Donor first name: {b['first_name']}. Language: {b['language']}. "
                f"Blood group needed: {b['blood_group']} ({b['component']}). Hospital: {b['hospital']}, about "
                f"{b['km']} km away. Needed by: {b['needed_by']}. Start the call now by greeting {b['first_name']}.")
    await _serve_call(ws, get_donor_runner(), b["donor_id"], call_id,
                      {"appointment_id": b["appointment_id"], "donor_id": b["donor_id"]}, "donor", briefing)


@app.post("/voice", tags=["voice"])
async def voice_once(request: Request, x_session_id: str = Header(DEFAULT_USER),
                     x_demo_token: str | None = Header(None), timeout_s: float = 30.0):
    """One spoken turn without a browser: body = raw PCM16 mono 16 kHz (or a WAV file).

    Opens a fresh Live session, streams the audio in real time, and returns the transcripts,
    tool calls, tool results and latency of the agent's reply.
    """
    check_token(x_demo_token)
    from google.adk.agents.live_request_queue import LiveRequestQueue
    from google.genai import types

    data = await request.body()
    if data[:4] == b"RIFF":
        import io
        import wave
        with wave.open(io.BytesIO(data)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                raise HTTPException(400, "WAV must be 16 kHz, mono, 16-bit. Use noise_test.py --to-pcm.")
            data = w.readframes(w.getnframes())
    engine.ensure_session(x_session_id)
    runner = get_runner()
    call_id = "voice-" + uuid.uuid4().hex[:8]
    await runner.session_service.create_session(app_name="eightdrops", user_id=x_session_id, session_id=call_id,
                                                state={"session_id": x_session_id})
    queue = LiveRequestQueue()
    LIVE_QUEUES.setdefault(x_session_id, set()).add(queue)
    timing = {"user_end": None}
    out = {"user_transcript": "", "agent_transcript": "", "tool_calls": [], "tool_results": [], "latency_ms": None,
           "audio_bytes": 0}
    audio = bytearray()

    async def emit(msg):
        t = msg["type"]
        if t == "user_caption" and msg["finished"]:
            out["user_transcript"] += msg["text"] + " "
        elif t == "agent_caption" and msg["finished"]:
            out["agent_transcript"] += msg["text"] + " "
        elif t == "audio":
            audio.extend(msg["data"])
            timing["spoke"] = True
        elif t == "tool_call":
            out["tool_calls"].append({"name": msg["name"], "args": msg["args"]})
        elif t == "tool_result":
            out["tool_results"].append({"name": msg["name"], "response": msg["response"]})
        elif t == "latency" and out["latency_ms"] is None:
            out["latency_ms"] = msg["ms"]

    async def send():
        step = 3200  # 100 ms
        for i in range(0, len(data), step):
            queue.send_realtime(types.Blob(mime_type="audio/pcm;rate=16000", data=data[i:i + step]))
            await asyncio.sleep(0.1)
        timing["user_end"] = time.time()
        for _ in range(15):  # 1.5 s of silence so voice activity detection ends the turn
            queue.send_realtime(types.Blob(mime_type="audio/pcm;rate=16000", data=b"\x00" * 3200))
            await asyncio.sleep(0.1)

    sender = asyncio.create_task(send())
    try:
        await asyncio.wait_for(_pump_events(runner, x_session_id, call_id, queue, emit, timing, stop_on_turn=True),
                               timeout=timeout_s)
    except asyncio.TimeoutError:
        out["error"] = "timeout"
    finally:
        sender.cancel()
        queue.close()
        LIVE_QUEUES.get(x_session_id, set()).discard(queue)
    out["audio_bytes"] = len(audio)
    if request.query_params.get("audio") == "1":
        out["agent_audio_wav_base64"] = base64.b64encode(pcm16_to_wav(bytes(audio), 24000)).decode()
    return out
