"""Developer-only check: does MIDI-GPT's server accept the remix setting?

Run from Terminal:
    bash -c 'cd ~/Documents/ChatGPT/"MIDI GPT" && .build/worker-env/bin/python scripts/remix_check.py'
Generates one take, then asks the server to remix it (amount 0.3, mode pitch) and compares.
Does not change the app.
"""
import json, os, secrets, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
token = secrets.token_hex(24)
env = dict(os.environ, MIDIGPT_APP_TOKEN=token, HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
worker = subprocess.Popen([sys.executable, str(ROOT / "worker" / "main.py"),
                           "--model", str(ROOT / ".build/models/expressive_medium-final.safetensors"),
                           "--data-root", str(ROOT / ".build" / f"remix-check-{int(time.time())}"),
                           "--parent-pid", str(os.getpid())],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
port = None
for line in worker.stdout:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if msg.get("event") == "ready":
        port = msg["port"]; break
if not port:
    sys.exit("Worker did not start.")

def call(path, body=None, raw=False, method=None):
    data = body if raw else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers={
        "X-MIDIGPT-Token": token, "Content-Type": "audio/midi" if raw else "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)

def notes_of(score):
    out = []
    for b, bar in enumerate(score["tracks"][1]["bars"]):
        for n in bar["notes"]:
            out.append((b, n["onset_ticks"], n["pitch"], n["duration_ticks"]))
    return sorted(out)

try:
    for _ in range(50):
        try:
            call("/health", method="GET"); break
        except Exception:
            time.sleep(0.2)
    try:
        info = call("/info", method="GET")
        print("Server says supports_remix:", json.dumps(info).find('"supports_remix": true') != -1)
    except Exception as exc:
        print("Could not read /info:", exc)

    src = ROOT / "Examples" / "Evening_Chords_8_Bars.mid"
    asset = call("/app/import?filename=" + urllib.parse.quote(src.name), src.read_bytes(), raw=True)
    prep = call("/app/prepare", {"asset_id": asset["id"], "track_id": asset["selected_track"],
                                 "instrument": 0, "temperature": 1.0, "max_notes": 8,
                                 "silence": 3, "seed": 1234})
    first = call("/generate", prep["payload"])
    take1 = notes_of(first["score"])
    print(f"Take 1: {len(take1)} notes")

    payload = json.loads(json.dumps(prep["payload"]))
    payload["request_id"] = payload["request_id"] + "r"
    payload["score"] = first["score"]
    track = payload["request"]["tracks"][1]
    track["autoregressive"] = False
    track.pop("attributes", None)
    track["controls"] = {"remix": {"amount": 0.3, "mode": "pitch"}}
    payload["request"]["config"]["seed"] = 99
    payload["request"]["config"]["novelty_check"] = False
    try:
        second = call("/generate", payload)
    except urllib.error.HTTPError as exc:
        print("RESULT: remix request REJECTED by the server:", exc.read().decode()[:400])
        sys.exit(1)
    if second.get("status") != "completed":
        print("RESULT: remix did not complete. Status:", second.get("status"), second.get("error"))
        sys.exit(1)
    take2 = notes_of(second["score"])
    same_rhythm = [(b, o) for b, o, _, _ in take1] == [(b, o) for b, o, _, _ in take2]
    changed = sum(1 for a, b in zip(take1, take2) if a[2] != b[2])
    print(f"Remixed take: {len(take2)} notes, same rhythm: {same_rhythm}, "
          f"pitches changed: {changed} of {len(take1)} (asked for about 30%)")
    print("RESULT: remix WORKS through the server" if same_rhythm and changed > 0
          else "RESULT: remix ran but the result looks unexpected; send this output to Claude")
finally:
    worker.terminate()
