"""Developer-only end-to-end worker validation; not an end-user setup step."""
import argparse
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import mido

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--bars", type=int, choices=[4, 8], default=4)
parser.add_argument("--instrument", type=int, default=0)
parser.add_argument("--count", type=int, choices=[1, 2, 3, 4], default=1)
parser.add_argument("--max-notes", type=int, default=8)
parser.add_argument("--silence", type=int, default=3)
parser.add_argument("--round-trip-chords", action="store_true")
args = parser.parse_args()
token = os.environ["MIDIGPT_APP_TOKEN"]
root = Path(__file__).resolve().parents[1]
source = root / "Examples" / f"Evening_Chords_{args.bars}_Bars.mid"
original = source.read_bytes()


def request(path, body=None, raw=False):
    data = body if raw else json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{args.port}" + path, data=data,
                                 headers={"X-MIDIGPT-Token": token,
                                          "Content-Type": "audio/midi" if raw else "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=650) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(exc.read().decode()) from exc


health = request("/health")
asset = request("/app/import?filename=" + urllib.parse.quote(source.name), original, raw=True)
reports = []
for n in range(args.count):
    prepared = request("/app/prepare", {"asset_id": asset["id"], "track_id": asset["selected_track"],
                                        "instrument": args.instrument, "temperature": 1,
                                        "max_notes": args.max_notes, "silence": args.silence,
                                        "seed": 41 + n})
    start = time.monotonic()
    result = request("/generate", prepared["payload"])
    take = request("/app/finish", {"job_id": prepared["job_id"], "response": result})
    midi = mido.MidiFile(file=io.BytesIO(Path(take["file_path"]).read_bytes()))
    assert midi.type == 1 and len(midi.tracks) == 2
    assert hashlib.sha256(source.read_bytes()).hexdigest() == asset["sha256"]
    assert source.read_bytes() == original
    active = {}
    notes = []
    tick = 0
    for msg in midi.tracks[1]:
        tick += msg.time
        if msg.type == "note_on" and msg.velocity > 0:
            assert msg.note not in active, "overlapping repeated pitch"
            active[msg.note] = (tick, msg.velocity)
        elif msg.type == "note_off" or msg.type == "note_on" and msg.velocity == 0:
            onset, velocity = active.pop(msg.note)
            assert tick > onset
            notes.append({"pitch": msg.note, "onset": onset, "duration": tick - onset, "velocity": velocity})
    assert not active and notes
    per_bar = [sum(n["onset"] // (4 * midi.ticks_per_beat) == b for n in notes) for b in range(args.bars)]
    assert max(per_bar) <= args.max_notes
    assert tick == args.bars * 4 * midi.ticks_per_beat
    report = {"bars": args.bars, "instrument": args.instrument, "seconds": round(time.monotonic() - start, 2),
              "notes_per_bar": per_bar, "pitches": [min(n["pitch"] for n in notes), max(n["pitch"] for n in notes)],
              "velocity_levels": len({n["velocity"] for n in notes}),
              "off_grid_onsets": sum(n["onset"] % (midi.ticks_per_beat // 12) != 0 for n in notes),
              "source_unchanged": True, "file": take["file_path"], "seed": take["seed"],
              "truncated": result["tokens"]["truncated"], "notes": notes}
    reports.append(report)
    print(json.dumps({k: v for k, v in report.items() if k != "notes"}), flush=True)
if args.round_trip_chords:
    melody = request("/app/promote", {"asset_id": asset["id"], "take_id": take["id"]})
    assert melody["detected_type"] == "melody"
    prepared = request("/app/prepare", {"asset_id": melody["id"], "track_id": melody["melody_track"],
                                        "creation": "chords", "seed_mode": "fixed", "base_seed": 41})
    payload = prepared["payload"]
    for _ in range(2):
        result = request("/generate", payload)
        chord_take = request("/app/finish", {"job_id": prepared["job_id"], "response": result})
        if "retry_payload" not in chord_take:
            break
        payload = chord_take["retry_payload"]
    assert chord_take["creation"] == "chords"
    assert len(chord_take["chord_names"]) == args.bars
    chord_file = Path(chord_take["file_path"])
    chord_midi = mido.MidiFile(chord_file)
    assert chord_midi.type == 1 and len(chord_midi.tracks) == 2
    assert any(msg.type == "note_on" and msg.velocity for msg in chord_midi.tracks[1])
    report = {"creation": "chords", "bars": args.bars, "chord_names": chord_take["chord_names"],
              "file": str(chord_file)}
    reports.append(report)
    print(json.dumps(report), flush=True)
out = root / ".build" / f"validation-{args.bars}bars-{args.instrument}-{int(time.time())}.json"
out.write_text(json.dumps(reports, indent=2))
