"""Developer-only check: do takes with the same seed, temperature and top-p come out identical?

Run from the project folder:
    .build/worker-env/bin/python scripts/seed_repeatability.py
Uses the development worker and the example 8-bar chords. Does not change the app.
"""
import hashlib, io, json, os, secrets, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path
import mido

ROOT = Path(__file__).resolve().parents[1]
SEED, TEMPERATURE, TOP_P, TAKES = 1234, 0.6, 0.95, 4
MAX_NOTES, SILENCE = 8, 7          # matches the Developer's screenshot settings
token = secrets.token_hex(24)
data_root = ROOT / ".build" / f"seed-check-{int(time.time())}"
env = dict(os.environ, MIDIGPT_APP_TOKEN=token, HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
worker = subprocess.Popen([sys.executable, str(ROOT / "worker" / "main.py"),
                           "--model", str(ROOT / ".build/models/expressive_medium-final.safetensors"),
                           "--data-root", str(data_root), "--parent-pid", str(os.getpid())],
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

def call(path, body=None, raw=False):
    data = body if raw else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers={
        "X-MIDIGPT-Token": token, "Content-Type": "audio/midi" if raw else "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)

try:
    for _ in range(50):
        try:
            call("/health"); break
        except Exception:
            time.sleep(0.2)
    src = ROOT / "Examples" / "Evening_Chords_8_Bars.mid"
    asset = call("/app/import?filename=" + urllib.parse.quote(src.name), src.read_bytes(), raw=True)
    results = []
    for n in range(1, TAKES + 1):
        prep = call("/app/prepare", {"asset_id": asset["id"], "track_id": asset["selected_track"],
                                     "instrument": 0, "temperature": TEMPERATURE,
                                     "max_notes": MAX_NOTES, "silence": SILENCE, "seed": SEED})
        payload = prep["payload"]
        payload["request"]["config"]["top_p"] = TOP_P
        result = call("/generate", payload)
        take = call("/app/finish", {"job_id": prep["job_id"], "response": result})
        midi = mido.MidiFile(file=io.BytesIO(Path(take["file_path"]).read_bytes()))
        notes, tick = [], 0
        for m in midi.tracks[1]:
            tick += m.time
            if m.type == "note_on" and m.velocity > 0:
                notes.append((tick, m.note, m.velocity))
        fingerprint = hashlib.sha256(json.dumps(notes).encode()).hexdigest()[:12]
        results.append(fingerprint)
        print(f"Take {n}: seed {take['seed']}, {len(notes)} notes, fingerprint {fingerprint}", flush=True)
    print()
    print(f"Settings: seed {SEED}, temperature {TEMPERATURE}, top-p {TOP_P}, "
          f"max notes/bar {MAX_NOTES}, silence {SILENCE * 10}%")
    print("RESULT: all four takes are IDENTICAL" if len(set(results)) == 1
          else f"RESULT: takes DIFFER ({len(set(results))} different versions out of {TAKES})")
finally:
    worker.terminate()
