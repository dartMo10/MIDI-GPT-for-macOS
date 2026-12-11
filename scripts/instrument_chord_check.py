"""Developer-only check: does Instrumental Influence change chord takes?

Run from Terminal:
    cd ~/Documents/ChatGPT/"MIDI GPT" && .build/worker-env/bin/python scripts/instrument_chord_check.py
For 2 melodies x 9 instruments, generates 4 chord takes each (same settings and the
same 4 fixed seeds for every instrument), then compares chords, rhythm and voicing.
Does not change the app. Output: .build/instrument-check-output.txt
"""
import json, os, secrets, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
from midi_adapter import parse_midi  # noqa: E402

MELODIES = [ROOT / ".build" / "Chord Mode Test Melody.mid",
            ROOT / ".build/seed-check-1796427808/2eec5cf350d548f0abc7d4dcda53545a/Evening_Chords_8_Bars_Melody_7ad29bf8.mid"]
INSTRUMENTS = [(0, "Acoustic piano"), (11, "Vibraphone"), (4, "Electric piano"), (16, "Organ"),
               (25, "Acoustic guitar"), (27, "Clean electric guitar"), (48, "String ensemble"),
               (89, "Warm synth pad"), (46, "Harp")]
BASE_SEED = 2026
OUT = ROOT / ".build" / "instrument-check-output.txt"
lines = []
def say(text=""):
    print(text, flush=True); lines.append(text)

token = secrets.token_hex(24)
env = dict(os.environ, MIDIGPT_APP_TOKEN=token, HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
worker = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "_worker_any_instrument.py"),
                           "--model", str(ROOT / ".build/models/expressive_medium-final.safetensors"),
                           "--data-root", str(ROOT / ".build" / f"instrument-check-{int(time.time())}"),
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
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.load(r)

def chord_take(settings):
    prep = call("/app/prepare", settings)
    payload = prep["payload"]
    for _ in range(3):
        result = call("/app/finish", {"job_id": prep["job_id"], "response": call("/generate", payload)})
        if "retry_payload" not in result:
            return result
        payload = result["retry_payload"]
    raise RuntimeError("too many retries")

def analyse(record):
    asset = parse_midi(Path(record["file_path"]).read_bytes(), "take.mid")
    track = max(asset.tracks, key=lambda t: len(t.notes))
    q = asset.ppq / 4  # sixteenth-note grid
    notes = sorted(track.notes, key=lambda n: (n.onset, n.pitch))
    onsets = sorted({round(n.onset / q) for n in notes})
    voicing = tuple((round(n.onset / q), n.pitch, round(n.duration / q)) for n in notes)
    return {"chords": tuple(record.get("chord_names", [])), "rhythm": tuple(onsets), "full": voicing,
            "onsets_per_bar": len(onsets) / asset.bars, "notes": len(notes),
            "mean_pitch": sum(n.pitch for n in notes) / max(1, len(notes)),
            "avg_len_beats": sum(n.duration for n in notes) / max(1, len(notes)) / asset.ppq,
            "repaired": len(record.get("repaired_chord_slots", []))}

try:
    for _ in range(50):
        try:
            call("/health", method="GET"); break
        except Exception:
            time.sleep(0.2)
    say(f"Instrument check  ·  {time.strftime('%Y-%m-%d %H:%M')}  ·  seeds {BASE_SEED}-{BASE_SEED + 3}")
    say("Settings: Key Auto, Simple, Sustained, 1 chord per bar, Resolve, Voicing 3, Temperature 1.0")
    for mel in MELODIES:
        asset = call("/app/import?filename=" + urllib.parse.quote(mel.name), mel.read_bytes(), raw=True)
        track_id = asset.get("melody_track", asset.get("selected_track", 0))
        say(); say(f"=== Melody: {mel.name}  (detected key {asset.get('detected_keys', {}).get(str(track_id), '?')})")
        results = {}
        for program, label in INSTRUMENTS:
            batch = secrets.token_hex(8)
            takes = []
            t0 = time.time()
            for index in range(1, 5):
                settings = {"asset_id": asset["id"], "track_id": track_id, "instrument": program,
                            "temperature": 1.0, "round": 1, "take_index": index, "strategy": "chain",
                            "creation": "chords", "seed_mode": "fixed", "base_seed": BASE_SEED,
                            "key": "auto", "chords_per_bar": 1, "ending": "resolve", "complexity": "simple",
                            "style": "sustained", "voicing": 3, "vary_chords": False, "batch_id": batch}
                try:
                    takes.append(analyse(chord_take(settings)))
                except Exception as exc:  # keep going; report the failure
                    takes.append({"error": str(exc)[:120]})
            results[label] = takes
            ok = [t for t in takes if "error" not in t]
            say(f"\n{label}  ({time.time() - t0:.0f}s)")
            for n, t in enumerate(takes, 1):
                if "error" in t:
                    say(f"  Take 1{chr(64 + n)}: FAILED {t['error']}"); continue
                say(f"  Take 1{chr(64 + n)}: {' · '.join(t['chords'])}  |  {t['onsets_per_bar']:.1f} hits/bar, "
                    f"avg note {t['avg_len_beats']:.1f} beats, mean pitch {t['mean_pitch']:.0f}, repaired {t['repaired']}")
            say(f"  Within these 4 takes: {len({t['chords'] for t in ok})} different progressions, "
                f"{len({t['rhythm'] for t in ok})} different rhythms, {len({t['full'] for t in ok})} different takes overall")
        base = results["Acoustic piano"]
        say(); say("Compared with Acoustic piano, take by take (same seed):")
        say(f"  {'Instrument':24} same chords  same rhythm  identical take")
        for label, takes in results.items():
            if label == "Acoustic piano":
                continue
            pairs = [(a, b) for a, b in zip(base, takes) if "error" not in a and "error" not in b]
            say(f"  {label:24} {sum(a['chords'] == b['chords'] for a, b in pairs)}/{len(pairs):<10} "
                f"{sum(a['rhythm'] == b['rhythm'] for a, b in pairs)}/{len(pairs):<11} "
                f"{sum(a['full'] == b['full'] for a, b in pairs)}/{len(pairs)}")
        every = [t for takes in results.values() for t in takes if "error" not in t]
        say(f"All instruments together: {len(every)} takes, {len({t['chords'] for t in every})} different progressions, "
            f"{len({t['rhythm'] for t in every})} different rhythms, {len({t['full'] for t in every})} different takes")
finally:
    worker.terminate()
    OUT.write_text("\n".join(lines) + "\nDONE\n")
    print(f"\nSaved to {OUT}")
