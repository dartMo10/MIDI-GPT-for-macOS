"""Regression checks for chord planning, slot repair and Reference promotion."""

import copy
import io
import sys
import tempfile
import unittest
from pathlib import Path

import mido

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
from chord_adapter import Key, Triad
from main import AssetStore, AuditionBody, FinishBody, PrepareBody, PromoteBody
from midi_adapter import parse_midi


def melody_clip(bars=4):
    clip = mido.MidiFile(ticks_per_beat=480)
    track = clip.add_track()
    track.append(mido.MetaMessage("set_tempo", tempo=600000))
    pitches = (62, 65, 69, 65, 67, 65, 64, 62, 70, 69, 67, 65, 69, 73, 64, 62)
    for index in range(bars * 4):
        pitch = pitches[index % len(pitches)]
        track.extend([mido.Message("note_on", note=pitch, velocity=71, time=80 if index else 0),
                      mido.Message("note_off", note=pitch, time=400)])
    track.append(mido.MetaMessage("end_of_track", time=80))
    stream = io.BytesIO()
    clip.save(file=stream)
    return stream.getvalue()


class ChordModeTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = AssetStore(Path(folder))
        self.addCleanup(self.store.auditions.cleanup)
        self.lead = self.store.add(melody_clip(), "Lead.mid")

    def prepare(self, **controls):
        settings = dict(asset_id=self.lead["id"], track_id=0, creation="chords",
                        chords_per_bar=2, seed_mode="fixed", base_seed=27, batch_id="test")
        return self.store.prepare(PrepareBody(**(settings | controls)))

    def finish(self, job, payload=None, score=None):
        payload = payload or job["payload"]
        return self.store.finish(FinishBody(job_id=job["job_id"], response={
            "request_id": payload["request_id"], "status": "completed", "seed": 27,
            "score": score or payload["score"],
            "generated_bars": {"1": payload["request"]["tracks"][1]["bars"]},
        }))

    def finish_with_empty_model(self, job):
        def empty_score(payload):
            score = copy.deepcopy(payload["score"])
            for bar in score["tracks"][1]["bars"]:
                bar["notes"] = []
            return score
        retry = self.finish(job, score=empty_score(job["payload"]))["retry_payload"]
        self.assertEqual(retry["request"]["config"]["num_candidates"], 1)
        return self.finish(job, retry, empty_score(retry))

    def test_detects_chords_melody_and_key(self):
        example = (ROOT / "Examples/Evening_Chords_4_Bars.mid").read_bytes()
        self.assertEqual(self.store.add(example, "Chords.mid")["detected_type"], "chords")
        self.assertEqual(self.lead["detected_type"], "melody")
        self.assertEqual(self.lead["detected_keys"][0], "D minor")
        self.assertEqual(Triad(10).name(Key(5, False)), "B♭")
        self.assertEqual(Triad(1, True).name(Key(9, False)), "C♯m")

    def test_masks_meter_context_and_both_cadences(self):
        for ending in ("resolve", "open"):
            job = self.prepare(ending=ending, key="B♭ major")
            payload = job["payload"]
            request = payload["request"]
            self.assertEqual(request["tracks"][0]["bars"], [])
            self.assertFalse(request["tracks"][0]["autoregressive"])
            self.assertEqual(request["config"]["context_keep"], [0])
            self.assertEqual(request["config"]["num_candidates"], 1)
            self.assertEqual(request["config"]["bars_per_step"], 1)
            target = request["tracks"][1]
            self.assertEqual(target["bars"], list(range(8)))
            self.assertEqual(target["bar_attributes"][0], {"bar_min_polyphony": 2, "bar_max_polyphony": 2})
            self.assertEqual([bar["ts_numerator"] for bar in payload["score"]["tracks"][0]["bars"]], [2] * 8)
            for slot in target["bar_controls"].values():
                self.assertEqual(len(slot["pitch_mask"]["pitch_classes"]), 3)
            record = self.finish_with_empty_model(job)
            names = record["chord_names"]
            self.assertEqual(len(names), 8)
            if ending == "resolve":
                self.assertEqual(names[-1], "B♭")
                self.assertIn(names[-2], ("F", "E♭"))
            else:
                self.assertIn(names[-1], ("F", "E♭"))
            self.assertEqual(record["settings"]["resolved_key"], "B♭ major")
            clip = Path(record["file_path"]).read_bytes()
            midi = parse_midi(clip, "Chord export.mid")
            self.assertEqual(midi.bars, 4)
            self.assertEqual(midi.tempo, 600000)
            self.assertEqual(len(midi.tracks), 1)
            for slot, (root, minor) in enumerate(record["chord_plan"]):
                notes = [note for note in midi.tracks[0].notes if note.onset // 960 == slot]
                self.assertEqual({note.pitch % 12 for note in notes}, Triad(root, minor).tones)
                self.assertTrue(all(note.onset + note.duration <= (slot + 1) * 960 for note in notes))

    def test_vary_chords_and_pitch_iteration_keep_exact_onsets(self):
        first = self.finish_with_empty_model(self.prepare())
        source = parse_midi(Path(first["file_path"]).read_bytes(), "First.mid").tracks[0]
        for vary in (False, True):
            job = self.prepare(source_take_id=first["id"], round=2, vary_chords=vary, amount=.4)
            payload = job["payload"]
            self.assertEqual(payload["request"]["config"]["num_candidates"], 1)
            self.assertEqual(payload["request"]["tracks"][1]["controls"]["remix"], {"amount": .4, "mode": "pitch"})
            # Feed silence twice to exercise the retry and deterministic repair paths.
            for bar in payload["score"]["tracks"][1]["bars"]:
                bar["notes"] = []
            retry = self.finish(job)["retry_payload"]
            for bar in retry["score"]["tracks"][1]["bars"]:
                bar["notes"] = []
            take = self.finish(job, retry)
            result = parse_midi(Path(take["file_path"]).read_bytes(), "Remix.mid").tracks[0]
            self.assertEqual([note.onset for note in result.notes], [note.onset for note in source.notes])
            self.assertEqual([note.duration for note in result.notes], [note.duration for note in source.notes])
            differences = sum(a != b for a, b in zip(first["chord_names"], take["chord_names"]))
            self.assertEqual(differences, 3 if vary else 0)
            self.assertEqual(take["source_name"], "1A")

    def test_promotes_chords_and_combines_audition_without_modifying_reference(self):
        take = self.finish_with_empty_model(self.prepare())
        asset_id = self.lead["id"]
        audition = self.store.audition(AuditionBody(asset_id=asset_id, track_id=0, take_id=take["id"]))
        self.assertEqual(len(mido.MidiFile(audition["file_path"]).tracks), 3)
        promoted = self.store.promote(PromoteBody(asset_id=asset_id, take_id=take["id"]))
        self.assertEqual(promoted["detected_type"], "chords")
        self.assertEqual(promoted["filename"], "Take 1A_Chords.mid")
        self.assertEqual(promoted["sha256"], take["midi_sha256"])
        self.assertEqual(self.store.asset(asset_id).original, melody_clip())


if __name__ == "__main__":
    unittest.main()
