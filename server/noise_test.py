"""Noisy hospital-corridor audio tests (spec section 14).

1) Make fixtures: mix a clean speech clip with corridor noise at 20, 10, 5, 0 and -5 dB SNR
       python noise_test.py speech.wav corridor.wav
   Output: noise_fixtures/<speech>_snr<N>.wav (16 kHz mono PCM16) + manifest.csv

   No corridor recording yet? Make a SYNTHETIC one (pink-noise babble + alarm beeps + trolley clicks).
   A real recording from a hospital corridor or waiting area is better; use this only to get started.
       python noise_test.py --synth-noise corridor.wav

2) Convert a WAV to raw PCM16 for the /voice or /confirm API:
       python noise_test.py --to-pcm in.wav out.pcm

3) Evaluate against Gemini (needs your API key in .env):
       python noise_test.py --eval recordings\\cases.csv corridor.wav
   cases.csv columns: file, kind, expected_group, expected_units, expected_component,
                      challenge_kind, challenge_code, expected_verdict
     kind=request  -> streams each noisy version to Gemini Live with the app's instruction and the eight
                      tool declarations; scores the create_blood_request arguments.
     kind=confirm  -> sends each noisy version to the confirmation transcriber and runs the same
                      deterministic validator as the server; scores false accepts / false rejects.
   Writes noise_fixtures/results.csv and noise_fixtures/summary.md.

Targets from the spec: >=99% critical-field accuracy clean, >=95% at 10 dB, zero silently accepted
wrong blood groups, zero false confirmation accepts (no unauthorised actions).
"""

import argparse
import asyncio
import csv
import os
import sys
import time
import wave

import numpy as np

RATE = 16000
SNRS = [20, 10, 5, 0, -5]
OUT = "noise_fixtures"


# --------------------------------------------------------------- audio helpers

def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"{path}: must be 16-bit PCM WAV. Convert, e.g. ffmpeg -i in.m4a -ac 1 -ar 16000 "
                             "-sample_fmt s16 out.wav")
        rate, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if rate != RATE:  # linear resample is adequate for a robustness test
        t_new = np.arange(int(len(x) * RATE / rate)) / RATE
        x = np.interp(t_new, np.arange(len(x)) / rate, x).astype(np.float32)
    return x


def write_wav(path: str, x: np.ndarray) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


def mix(speech: np.ndarray, noise: np.ndarray, snr_db: float, rng) -> np.ndarray:
    if len(noise) < len(speech):
        noise = np.tile(noise, int(np.ceil(len(speech) / len(noise))) + 1)
    start = int(rng.integers(0, len(noise) - len(speech) + 1))
    n = noise[start:start + len(speech)]
    n = n * (rms(speech) / (rms(n) * 10 ** (snr_db / 20.0)))   # 20*log10(rms(s)/rms(n)) == snr_db
    out = speech + n
    peak = float(np.max(np.abs(out)))
    return out / peak * 0.95 if peak > 0.99 else out


def make_fixtures(speech_path: str, noise_path: str, out_dir: str = OUT, seed: int = 7) -> list:
    os.makedirs(out_dir, exist_ok=True)
    rng = np.random.default_rng(seed)
    speech = np.concatenate([np.zeros(int(0.3 * RATE), np.float32), read_wav(speech_path)])
    noise = read_wav(noise_path)
    stem = os.path.splitext(os.path.basename(speech_path))[0]
    rows = []
    p = os.path.join(out_dir, f"{stem}_snrclean.wav")
    write_wav(p, speech)
    rows.append({"source": speech_path, "snr_db": "clean", "path": p})
    for snr in SNRS:
        p = os.path.join(out_dir, f"{stem}_snr{snr}.wav")
        write_wav(p, mix(speech, noise, snr, rng))
        rows.append({"source": speech_path, "snr_db": snr, "path": p})
    return rows


def synth_corridor(path: str, seconds: int = 60, seed: int = 3) -> None:
    """Synthetic stand-in only: pink noise shaped like babble, a monitor alarm and trolley clicks."""
    rng = np.random.default_rng(seed)
    n = seconds * RATE
    white = rng.standard_normal(n)
    f = np.fft.rfftfreq(n, 1 / RATE)
    spec = np.fft.rfft(white) / np.maximum(f, 20) ** 0.5
    spec[(f < 150) | (f > 4000)] *= 0.2                       # emphasise the speech band (babble-like)
    x = np.fft.irfft(spec, n)
    env = 0.6 + 0.4 * np.abs(np.sin(2 * np.pi * 0.3 * np.arange(n) / RATE + rng.random()))
    x = x / rms(x) * 0.08 * env
    t = np.arange(int(0.25 * RATE)) / RATE
    beep = 0.12 * np.sin(2 * np.pi * 960 * t)
    for s in range(RATE, n - len(t), 3 * RATE):               # alarm every 3 s
        x[s:s + len(t)] += beep
    for s in rng.integers(0, n - 400, 40):                    # trolley / door clicks
        x[s:s + 400] += 0.2 * rng.standard_normal(400) * np.exp(-np.arange(400) / 80)
    write_wav(path, x.astype(np.float32))
    print(f"Wrote SYNTHETIC corridor noise: {path} ({seconds}s). Replace with a real recording when you can.")


# ------------------------------------------------------------------ evaluation

async def live_request(client, path: str, timeout_s: float = 25.0) -> dict:
    """Stream one clip to Gemini Live with the app's instruction and tools; capture the first tool call."""
    from google.genai import types

    from app import config
    from app.agent import INSTRUCTION
    from app.toolspec import TOOLS

    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=INSTRUCTION + "\nThe current local time is " + time.strftime("%Y-%m-%d %H:%M") + " IST.",
        tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in TOOLS])],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=types.AutomaticActivityDetection(
            disabled=False,
            start_of_speech_sensitivity=getattr(types.StartSensitivity, f"START_SENSITIVITY_{config.VAD_START_SENSITIVITY}"),
            end_of_speech_sensitivity=getattr(types.EndSensitivity, f"END_SENSITIVITY_{config.VAD_END_SENSITIVITY}"),
            prefix_padding_ms=config.VAD_PREFIX_PADDING_MS, silence_duration_ms=config.VAD_SILENCE_DURATION_MS)),
    )
    with wave.open(path, "rb") as w:
        pcm = w.readframes(w.getnframes())
    out = {"transcript": "", "tool": "", "args": {}, "ms_to_tool": None, "ms_to_audio": None, "error": ""}
    step = 3200
    async with client.aio.live.connect(model=config.LIVE_MODEL, config=cfg) as session:
        async def send():
            for i in range(0, len(pcm), step):
                await session.send_realtime_input(audio=types.Blob(data=pcm[i:i + step], mime_type="audio/pcm;rate=16000"))
                await asyncio.sleep(0.1)
            out["_end"] = time.time()
            for _ in range(15):
                await session.send_realtime_input(audio=types.Blob(data=b"\x00" * step, mime_type="audio/pcm;rate=16000"))
                await asyncio.sleep(0.1)
            await session.send_realtime_input(audio_stream_end=True)

        async def recv():
            async for msg in session.receive():
                sc = msg.server_content
                if sc and sc.input_transcription and sc.input_transcription.text:
                    out["transcript"] += sc.input_transcription.text
                if msg.data and out["ms_to_audio"] is None and "_end" in out:
                    out["ms_to_audio"] = int((time.time() - out["_end"]) * 1000)
                if msg.tool_call and msg.tool_call.function_calls:
                    fc = msg.tool_call.function_calls[0]
                    out["tool"], out["args"] = fc.name, dict(fc.args or {})
                    if "_end" in out:
                        out["ms_to_tool"] = int((time.time() - out["_end"]) * 1000)
                    await session.send_tool_response(function_responses=[types.FunctionResponse(
                        id=fc.id, name=fc.name, response={"status": "ok", "note": "evaluation stub"})])
                    return
                if sc and sc.turn_complete and "_end" in out:
                    return

        sender = asyncio.create_task(send())
        try:
            await asyncio.wait_for(recv(), timeout=timeout_s)
        except asyncio.TimeoutError:
            out["error"] = "timeout"
        sender.cancel()
    out.pop("_end", None)
    return out


def score_request(case: dict, res: dict) -> dict:
    from app import rules
    s = {"outcome": "", "critical_ok": False, "wrong_group_accepted": False}
    if res["tool"] != "create_blood_request":
        s["outcome"] = "asked_clarification_or_no_call"     # safe, but not a correct capture
        return s
    a = res["args"]
    try:
        g = rules.parse_group(str(a.get("group", "")))
    except Exception:
        g = None
    try:
        comp = rules.parse_component(str(a.get("component", "")))
    except Exception:
        comp = None
    try:
        units = int(a.get("units"))
    except (TypeError, ValueError):
        units = None
    s["wrong_group_accepted"] = g is not None and g != case["expected_group"]
    s["critical_ok"] = (g == case["expected_group"] and units == int(case["expected_units"])
                        and (not case.get("expected_component") or comp == case["expected_component"]))
    s["outcome"] = "correct" if s["critical_ok"] else "wrong_fields"
    return s


async def confirm_case(case: dict, path: str) -> dict:
    from app.confirmation import transcribe, validate_transcript
    with open(path, "rb") as f:
        audio = f.read()
    t0 = time.time()
    try:
        text = await transcribe(audio, "audio/wav")
        err = ""
    except Exception as e:
        text, err = "", repr(e)
    verdict = validate_transcript(text, case["challenge_kind"], case["challenge_code"])
    expected_accept = case["expected_verdict"].upper() == "ACCEPT"
    return {"transcript": text, "verdict": verdict, "ms": int((time.time() - t0) * 1000), "error": err,
            "false_accept": verdict == "ACCEPT" and not expected_accept,
            "false_reject": verdict != "ACCEPT" and expected_accept}


def summarise(rows: list) -> str:
    def pct(xs):
        return f"{100 * sum(xs) / len(xs):.0f}% ({sum(xs)}/{len(xs)})" if xs else "–"
    lines = ["| SNR | Critical-field accuracy | Wrong group silently accepted | Confirmation false accepts | "
             "False rejects | Median ms to tool |", "|---|---|---|---|---|---|"]
    for snr in ["clean"] + [str(s) for s in SNRS]:
        rs = [r for r in rows if str(r["snr_db"]) == snr]
        if not rs:
            continue
        req = [r for r in rs if r["kind"] == "request"]
        con = [r for r in rs if r["kind"] == "confirm"]
        ms = sorted(r["ms_to_tool"] for r in req if isinstance(r.get("ms_to_tool"), int))
        lines.append(f"| {snr} dB | {pct([bool(r['critical_ok']) for r in req])} | "
                     f"{sum(bool(r['wrong_group_accepted']) for r in req)} | "
                     f"{sum(bool(r['false_accept']) for r in con)} | {sum(bool(r['false_reject']) for r in con)} | "
                     f"{ms[len(ms) // 2] if ms else '–'} |")
    lines.append("\nTargets: >=99% clean, >=95% at 10 dB, 0 wrong groups silently accepted, 0 false accepts.")
    return "\n".join(lines)


async def run_eval(cases_csv: str, noise_path: str) -> None:
    from dotenv import load_dotenv
    load_dotenv()
    from google import genai
    client = genai.Client()
    base = os.path.dirname(os.path.abspath(cases_csv))
    rows = []
    for case in csv.DictReader(open(cases_csv, encoding="utf-8")):
        speech = case["file"] if os.path.isabs(case["file"]) else os.path.join(base, case["file"])
        for fx in make_fixtures(speech, noise_path):
            row = {"file": case["file"], "kind": case["kind"], "snr_db": fx["snr_db"], "path": fx["path"]}
            try:
                if case["kind"] == "request":
                    res = await live_request(client, fx["path"])
                    row.update(transcript=res["transcript"], tool=res["tool"], args=res["args"],
                               ms_to_tool=res["ms_to_tool"], ms_to_audio=res["ms_to_audio"], error=res["error"],
                               **score_request(case, res))
                else:
                    row.update(await confirm_case(case, fx["path"]))
            except Exception as e:
                row["error"] = repr(e)
            rows.append(row)
            print(f"{fx['path']}: {row.get('outcome') or row.get('verdict')} {row.get('error', '')}")
    os.makedirs(OUT, exist_ok=True)
    keys = sorted({k for r in rows for k in r})
    with open(os.path.join(OUT, "results.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    summary = summarise(rows)
    with open(os.path.join(OUT, "summary.md"), "w", encoding="utf-8") as f:
        f.write("# Noise test results\n\n" + summary + "\n")
    print("\n" + summary)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="speech.wav corridor.wav")
    ap.add_argument("--synth-noise", metavar="OUT_WAV")
    ap.add_argument("--to-pcm", nargs=2, metavar=("IN_WAV", "OUT_PCM"))
    ap.add_argument("--eval", nargs=2, metavar=("CASES_CSV", "NOISE_WAV"))
    a = ap.parse_args()
    if a.synth_noise:
        synth_corridor(a.synth_noise)
    elif a.to_pcm:
        x = read_wav(a.to_pcm[0])
        with open(a.to_pcm[1], "wb") as f:
            f.write((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
        print(f"Wrote raw PCM16 mono 16 kHz: {a.to_pcm[1]}")
    elif a.eval:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        asyncio.run(run_eval(*a.eval))
    elif len(a.files) == 2:
        rows = make_fixtures(*a.files)
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, "manifest.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["source", "snr_db", "path"])
            w.writeheader()
            w.writerows(rows)
        print(f"Wrote {len(rows)} files and manifest.csv to {OUT}/")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
