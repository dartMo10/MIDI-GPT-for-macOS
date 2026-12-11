import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "worker"), str(ROOT / "scripts")]
import mido
from make_examples import chord_example
from midi_adapter import MidiInputError, generation_payload, melody_bytes, parse_midi
from main import AssetStore, FinishBody, PrepareBody


def encoded(midi):
    out = io.BytesIO()
    midi.save(file=out)
    return out.getvalue()


def score_for(asset, ppq=1920):
    return {"resolution": ppq, "tracks": [
        {"bars": [{"notes": []} for _ in range(asset.bars)]},
        {"track_type": "melodic", "bars": [
            {"notes": [{"pitch": 72 + i, "velocity": 76 + i,
                        "onset_ticks": 31, "duration_ticks": 1200}]}
            for i in range(asset.bars)
        ]},
    ]}


class MidiAdapterTests(unittest.TestCase):
    def setUp(self):
        self.data = encoded(chord_example())
        self.asset = parse_midi(self.data, "Example.mid")

    def test_four_and_eight_bars_and_original_bytes(self):
        for bars in (4, 8):
            data = encoded(chord_example(bars))
            asset = parse_midi(data, "example.mid")
            self.assertEqual(asset.bars, bars)
            self.assertEqual(asset.original, data)
            self.assertEqual(asset.sha256, hashlib.sha256(data).hexdigest())
            self.assertEqual(len(asset.tracks), 1)
            self.assertEqual(len(asset.tracks[0].notes), bars * 4)

    def test_reject_non_four_four_and_tempo_changes(self):
        midi = chord_example()
        midi.tracks[0][2] = mido.MetaMessage("time_signature", numerator=3, denominator=4)
        with self.assertRaisesRegex(MidiInputError, "4/4"):
            parse_midi(encoded(midi), "meter.mid")
        midi = chord_example()
        midi.tracks[0].insert(3, mido.MetaMessage("set_tempo", tempo=500000, time=1920))
        midi.tracks[0][-1].time -= 1920
        with self.assertRaisesRegex(MidiInputError, "constant tempo"):
            parse_midi(encoded(midi), "tempo.mid")

    def test_late_tempo_is_not_applied_to_clip_start(self):
        midi = chord_example()
        midi.tracks[0][1].time = 480
        midi.tracks[0][-1].time -= 480
        with self.assertRaisesRegex(MidiInputError, "constant tempo"):
            parse_midi(encoded(midi), "late.mid")

    def test_reject_partial_bars_and_missing_note_off(self):
        midi = chord_example()
        midi.tracks[0][-1].time = 7000
        midi.tracks[1][-2].time = 100
        with self.assertRaises(MidiInputError):
            parse_midi(encoded(midi), "partial.mid")
        midi = chord_example()
        midi.tracks[1].pop(-2)
        with self.assertRaisesRegex(MidiInputError, "without note-offs"):
            parse_midi(encoded(midi), "unbalanced.mid")

    def test_preserves_controllers_as_original_only(self):
        midi = chord_example()
        midi.tracks[1].insert(2, mido.Message("control_change", control=64, value=127))
        data = encoded(midi)
        asset = parse_midi(data, "pedal.mid")
        self.assertEqual(asset.original, data)
        self.assertTrue(asset.warnings)
        payload = generation_payload(asset, 0, 42, .9, 6, 4, "test", 123)
        self.assertEqual(payload["request"]["tracks"][0]["bars"], [])
        self.assertFalse(payload["request"]["tracks"][0]["ignore"])
        self.assertEqual(payload["request"]["config"]["context_keep"], [0])
        self.assertEqual(payload["score"]["tracks"][1]["instrument"], 42)
        self.assertEqual(payload["request"]["tracks"][1]["attributes"]["silence_proportion"], 4)

    def test_export_target_only_and_accurate_time_origin(self):
        data, stats = melody_bytes(self.asset, score_for(self.asset), 42, 8)
        midi = mido.MidiFile(file=io.BytesIO(data))
        self.assertEqual(midi.type, 1)
        self.assertEqual(len(midi.tracks), 2)
        self.assertEqual(midi.ticks_per_beat, 1920)
        self.assertEqual([m.tempo for m in midi.tracks[0] if m.type == "set_tempo"], [self.asset.tempo])
        starts = []
        tick = 0
        for msg in midi.tracks[1]:
            tick += msg.time
            if msg.type == "note_on":
                starts.append((tick, msg.note))
        self.assertEqual(starts, [(31 + i * 7680, 72 + i) for i in range(4)])
        self.assertEqual(tick, 4 * 7680)
        self.assertEqual(stats["note_count"], 4)
        self.assertEqual(self.asset.original, self.data)

    def test_reject_bad_velocity_and_density_overflow(self):
        score = score_for(self.asset)
        score["tracks"][1]["bars"][0]["notes"][0]["velocity"] = 0
        with self.assertRaisesRegex(MidiInputError, "invalid pitch"):
            melody_bytes(self.asset, score, 42, 8)

    def test_repeated_pitch_overlap_repaired_but_other_overlap_retained(self):
        score = score_for(self.asset)
        score["tracks"][1]["bars"][0]["notes"][0]["duration_ticks"] = 10000
        score["tracks"][1]["bars"][1]["notes"][0]["pitch"] = 72
        data, stats = melody_bytes(self.asset, score, 42, 8)
        self.assertEqual(stats["overlap_repairs"], 1)
        midi = mido.MidiFile(file=io.BytesIO(data))
        tick = 0
        repeated = []
        for event in midi.tracks[1]:
            tick += event.time
            if event.type in ("note_on", "note_off") and event.note == 72:
                repeated.append((tick, event.type))
        self.assertEqual(repeated[:3], [(31, "note_on"), (7711, "note_off"), (7711, "note_on")])
        score["tracks"][1]["bars"][1]["notes"][0]["pitch"] = 73
        _, stats = melody_bytes(self.asset, score, 42, 8)
        self.assertEqual(stats["overlap_repairs"], 0)
        score = score_for(self.asset)
        score["tracks"][1]["bars"][0]["notes"] *= 9
        with self.assertRaisesRegex(MidiInputError, "exceeded"):
            melody_bytes(self.asset, score, 42, 8)

    def test_finish_rejects_partial_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AssetStore(Path(tmp))
            imported = store.add(self.data, "Example.mid")
            prepared = store.prepare(PrepareBody(asset_id=imported["id"], track_id=0))
            result = {"request_id": prepared["payload"]["request_id"], "status": "completed",
                      "score": score_for(self.asset), "generated_bars": {"1": [0, 1, 2, 3]},
                      "dropped_context": [], "tokens": {"truncated": True}, "seed": 123}
            with self.assertRaisesRegex(MidiInputError, "context"):
                store.finish(FinishBody(job_id=prepared["job_id"], response=result))
            result["tokens"]["truncated"] = False
            record = store.finish(FinishBody(job_id=prepared["job_id"], response=result))
            self.assertEqual(record, store.finish(FinishBody(job_id=prepared["job_id"], response=result)))
            self.assertTrue(Path(record["file_path"]).is_file())
            self.assertEqual((Path(tmp) / imported["id"] / "Original.mid").read_bytes(), self.data)
            self.assertEqual(hashlib.sha256(self.data).hexdigest(), record["source_sha256"])

    def test_melody_finish_lifts_velocity_once_and_only_single_line_trims_sustained_overlaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AssetStore(Path(tmp))
            self.addCleanup(store.auditions.cleanup)
            imported = store.add(self.data, "Example.mid")
            score = score_for(self.asset)
            bars = score["tracks"][1]["bars"]
            bars[0]["notes"] = [
                {"pitch": pitch, "velocity": velocity, "onset_ticks": start, "duration_ticks": duration}
                for pitch, velocity, start, duration in (
                    (60, 1, 480, 4500), (61, 32, 960, 960),
                    (62, 63, 2400, 1200), (63, 64, 3840, 1140),
                )
            ]
            bars[1]["notes"][0]["duration_ticks"] = 5000
            bars[1]["notes"][0]["velocity"] = 127

            def finish(melody, source=None, mode="pitch"):
                prepared = store.prepare(PrepareBody(
                    asset_id=imported["id"], track_id=0, melody=melody, mode=mode,
                    source_take_id=source["id"] if source else None,
                ))
                result = {"request_id": prepared["payload"]["request_id"], "status": "completed",
                          "score": score, "generated_bars": {"1": [0, 1, 2, 3]}}
                record = store.finish(FinishBody(job_id=prepared["job_id"], response=result))
                take = parse_midi(Path(record["file_path"]).read_bytes(), record["filename"])
                return record, take.tracks[0].notes

            for mode in ("single", "light", "poly"):
                with self.subTest(melody=mode):
                    source, notes = finish(mode)
                    self.assertEqual([note.velocity for note in notes[:5]], [54, 59, 64, 64, 127])
                    self.assertEqual([note.onset for note in notes[:4]], [480, 960, 2400, 3840])
                    self.assertEqual([note.duration for note in notes[:5]],
                                     [1920 if mode == "single" else 4500, 960, 1200, 1140, 5000])
                    self.assertEqual(source["stats"].get("single_line_overlap_repairs", 0), int(mode == "single"))
            single, single_notes = finish("single")
            for remix_mode in ("pitch", "full"):
                with self.subTest(remix=remix_mode):
                    take, notes = finish("light", source=single, mode=remix_mode)
                    self.assertEqual(take["settings"]["melody"], "single")
                    self.assertEqual(notes, single_notes)

    def test_single_line_preserves_simultaneous_onsets_with_a_brief_lower_note(self):
        score = score_for(self.asset, ppq=1921)
        first = score["tracks"][1]["bars"][0]["notes"][0]
        first["duration_ticks"] = 2000
        score["tracks"][1]["bars"][0]["notes"].append(dict(first, pitch=76))
        data, stats = melody_bytes(self.asset, score, 42, 8, single_line=True)
        notes = parse_midi(data, "Single-line.mid").tracks[0].notes
        self.assertEqual([(n.pitch, n.onset, n.duration) for n in notes[:2]], [(72, 31, 960), (76, 31, 2000)])
        self.assertEqual(stats["single_line_overlap_repairs"], 1)


if __name__ == "__main__":
    unittest.main()
