<p align="center"><img src="docs/logo.png" width="96" alt="8Drops logo"></p>

# 8Drops: voice agent for emergency blood coordination

**Team 8Drops** · YourStory × Google *Build with Gemini* hackathon · Open Innovation: Real-World Voice AI with Google Gemini

8Drops is a multilingual voice agent built on **Gemini Live** and the **Google Agent Development Kit (ADK)**. A patient's family or a hospital coordinator says what the doctor prescribed, in their own language, from a noisy hospital corridor. 8Drops then:

- **Asks for the caller's language first** (English, Hindi, Telugu, Tamil, Kannada and more) and speaks it throughout.
- **Collects the request naturally:** patient age, blood group with Rh, component, units, any hospital, and an exact deadline. It asks instead of guessing when the caller says things like "positive", "bottles" or "tomorrow".
- **Searches every connected blood centre and hospital.** It skips expired, recalled, stale, untested and safety-stock units, and those at centres with a lapsed licence. It then **blocks the best units network-wide** so no one else can take them.
- **Takes no action without spoken consent.** Nothing is allocated and no donor is contacted until the caller says a short code, for example *"confirm reserve four seven"*, which **the server checks, not the AI**. A casual "yes", a negation, or a wrong, expired or replayed code is rejected.
- **Falls back to donors.** When stock is short, it finds eligible donors in widening radius bands and **calls them by voice**. When both sides consent, it **connects the donor and the family directly**.
- **Shows live progress.** The web app and the Android app show status, allocated and blocked units, a timeline, alerts and a full audit trail.

> **For evaluators:** this prototype runs on a **simulated partner network and synthetic data**. It is not for patient use. In an emergency, alert hospital staff or call 108.

## Try it

| What | Where |
|---|---|
| Android app (signed APK) | [Download 8Drops.apk](https://github.com/KunreddyRajashekarReddy/8drops-android/raw/apk/8Drops.apk), built automatically by GitHub Actions from `android/` |
| Web app + API server | [`server/`](server). Run it locally (below). Interactive API docs are at `/docs` |
| Tool schemas (Gemini Live / ADK) | [`server/TOOL_SCHEMAS.md`](server/TOOL_SCHEMAS.md) |
| Spec coverage and known limits | [`server/SPEC_COVERAGE.md`](server/SPEC_COVERAGE.md) |
| Noisy-corridor audio tests | [`server/noise_test.py`](server/noise_test.py) and [`server/recordings/cases.csv`](server/recordings/cases.csv) |

### Run the server and web app (Windows, macOS or Linux)
```bash
cd server
python -m pip install -r requirements.txt
cp .env.example .env          # Windows: copy .env.example .env
# put your Gemini API key in .env (GOOGLE_API_KEY=...)
python -m unittest -v         # 45 tests, no Google calls needed
python -m uvicorn main:app --host 0.0.0.0 --port 5050
```
- Open **http://localhost:5050** for the voice web app (use `localhost`, because browsers only allow the microphone there).
- Open **http://localhost:5050/docs** for the API.
- To use the **Android app**, install the APK on a phone on the same Wi-Fi. When the app asks for the server address, enter `http://<your PC's IPv4 address>:5050`.

### 3-minute demo script
1. Pick a language, then say: *"34 year old patient, B negative, two units red cells, Demo Children's and Maternity Hospital, planned surgery, tomorrow 8 AM."*
2. 8Drops reads the request back and **blocks the best units in the network**. Say "yes": it asks for the code. Say the code: the units are allocated.
3. Interrupt the agent mid-sentence: it stops and listens.
4. Say "find donors nearby" and agree to share contacts. Say the donor code, then answer the donor's call from the **Donate** tab. A contact card appears on both sides.
5. Open **Requests**: you see the status, progress, units, donors and the timeline.

## Architecture
```
 Web app / Android app ──WebSocket (PCM16 16 kHz up, 24 kHz down)──► FastAPI (server/main.py)
        │                                                              │ ADK Runner.run_live
        │ spoken code (inline or push-to-talk)                         ▼
        └──► confirmation service (server-side check) ──► Gemini Live (native audio) + 10 typed tools
                                                               │
                         policy and transaction engine (server/app/engine.py)
             requests · line items · network holds · reservations · donors · appointments
             · single-use action proposals · consent · contact exchange · append-only audit · outbox
```
- **Repository layout:**
  - `server/`: Python FastAPI app, ADK agents, engine, tests and noise harness.
  - `android/`: Kotlin + Jetpack Compose app.
  - `.github/workflows/`: APK build and server tests.
- **Tech:** Gemini Live API, Google ADK (`google-adk`), `google-genai`, FastAPI, SQLite (stand-in for PostgreSQL), Kotlin/Compose and OkHttp.
