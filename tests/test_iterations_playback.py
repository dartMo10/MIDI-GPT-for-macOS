"""Behavior checks for remix lineage and temporary, source-safe auditions."""
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'worker'), str(ROOT / 'scripts'), str(ROOT / 'tests')]
import mido
from pydantic import ValidationError
from main import AssetStore, PrepareBody, FinishBody, AuditionBody
from midi_adapter import MidiInputError, audition_bytes, parse_midi, reference_melody
from make_examples import chord_example
from test_midi_adapter import encoded, score_for


def notes(midi, index):
    tick = 0
    events = []
    for event in midi.tracks[index]:
        tick += event.time
        if event.type in ('note_on', 'note_off'):
            events.append((tick, event.type, event.note, event.velocity, event.channel))
    return events


class IterationPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AssetStore(Path(self.temp.name))
        self.addCleanup(self.store.auditions.cleanup)
        self.data = encoded(chord_example())
        self.asset_id = self.store.add(self.data, 'Chords.mid')['id']
        self.asset = self.store.asset(self.asset_id)

    def finish(self, prepared, score=None):
        return self.store.finish(FinishBody(job_id=prepared['job_id'], response={
            'request_id': prepared['payload']['request_id'], 'status': 'completed',
            'score': score or score_for(self.asset), 'generated_bars': {'1': [0, 1, 2, 3]},
            'seed': prepared['payload']['request']['config']['seed']}))

    def first(self, **kwargs):
        prepared = self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0, **kwargs))
        return self.finish(prepared)

    def test_remix_inherits_source_controls_and_records_lineage(self):
        first = self.first(instrument=42, temperature=.9, max_notes=6, silence=7)
        prepared = self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0,
            source_take_id=first['id'], instrument=73, temperature=1.4, max_notes=1,
            round=2, take_index=1, strategy='fan', mode='full', amount=.4))
        payload = prepared['payload']
        target = payload['request']['tracks'][1]
        self.assertFalse(target['autoregressive'])
        self.assertNotIn('attributes', target)
        self.assertEqual(target['controls']['remix'], {'mode': 'full', 'amount': .4})
        self.assertEqual(payload['request']['config']['tracks_per_step'], 1)
        self.assertEqual(payload['score']['tracks'][1]['instrument'], 42)
        self.assertEqual(payload['request']['config']['temperature'], .9)
        self.assertEqual(payload['request']['config']['density_hard_limit'], 6)
        self.assertTrue(payload['score']['tracks'][1]['bars'][0]['notes'])
        # Chords were converted from 480 to 1920 PPQ, without changing duration.
        self.assertEqual(payload['score']['tracks'][0]['bars'][0]['notes'][0]['duration_ticks'], 7680)
        second = self.finish(prepared)
        self.assertEqual((first['name'], second['name'], second['source_name']), ('1A', '2A', '1A'))
        self.assertEqual(second['source_take_id'], first['id'])
        self.assertEqual((second['mode'], second['amount']), ('full', .4))
        self.assertEqual(second['settings']['strategy'], 'fan')
        self.assertEqual(second['settings']['silence'], 7)
        self.assertGreaterEqual(second['seed'], 0)
        disk = json.loads(Path(second['file_path']).with_suffix('.json').read_text())
        self.assertEqual(disk, second)

    def test_remix_uses_the_exported_note_endings(self):
        score = score_for(self.asset)
        score['tracks'][1]['bars'][-1]['notes'][0]['duration_ticks'] = 20000
        prepared = self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0))
        first = self.finish(prepared, score)
        remix = self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0, source_take_id=first['id']))
        last = remix['payload']['score']['tracks'][1]['bars'][-1]['notes'][0]
        self.assertEqual(last['duration_ticks'], 7680 - 31)

    def test_pitch_remix_retains_source_timing_lengths_and_velocity(self):
        first = self.first()
        prepared = self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0,
            source_take_id=first['id'], take_index=2))
        score = score_for(self.asset)
        for bar in score['tracks'][1]['bars']:
            note = bar['notes'][0]
            note.update(onset_ticks=88, duration_ticks=3000, velocity=110, pitch=80)
        remixed = self.finish(prepared, score)
        original = mido.MidiFile(first['file_path'])
        result = mido.MidiFile(remixed['file_path'])
        old = notes(original, 1)
        new = notes(result, 1)
        self.assertEqual([e[0] for e in old], [e[0] for e in new])
        self.assertEqual([e[3] for e in old], [e[3] for e in new])
        self.assertEqual({e[2] for e in new}, {80})
        full_prepared = self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0,
            source_take_id=first['id'], take_index=3, mode='full'))
        full = mido.MidiFile(self.finish(full_prepared, score)['file_path'])
        full_notes = notes(full, 1)
        self.assertEqual([e[0] for e in old if e[1] == 'note_on'],
                         [e[0] for e in full_notes if e[1] == 'note_on'])
        self.assertNotEqual([e[0] for e in old if e[1] == 'note_off'],
                            [e[0] for e in full_notes if e[1] == 'note_off'])

    def test_invalid_reference_or_changed_take_rejected(self):
        with self.assertRaises(MidiInputError):
            self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0, source_take_id='missing'))
        first = self.first()
        Path(first['file_path']).write_bytes(b'changed')
        with self.assertRaisesRegex(MidiInputError, 'changed'):
            self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0, source_take_id=first['id']))
        with self.assertRaises(MidiInputError):
            self.store.audition(AuditionBody(asset_id=self.asset_id, track_id=0, take_id=first['id']))

    def test_invalid_iteration_settings_rejected(self):
        for changes in ({'amount': 0}, {'amount': float('nan')}, {'mode': 'bad'},
                        {'strategy': 'bad'}, {'take_index': 5}, {'round': 0}):
            with self.assertRaises(ValidationError):
                PrepareBody(asset_id=self.asset_id, track_id=0, **changes)

    def test_combined_audition_preserves_inputs_and_separates_channels(self):
        take = self.first(instrument=42)
        original_path = Path(self.temp.name) / self.asset_id / 'Original.mid'
        before = {p: p.read_bytes() for p in (original_path, Path(take['file_path']))}
        original = self.store.audition(AuditionBody(asset_id=self.asset_id, track_id=0))
        mixed = self.store.audition(AuditionBody(asset_id=self.asset_id, track_id=0, take_id=take['id']))
        chords = mido.MidiFile(original['file_path'])
        combined = mido.MidiFile(mixed['file_path'])
        self.assertEqual((len(chords.tracks), len(combined.tracks)), (2, 3))
        self.assertEqual([(e[0] / chords.ticks_per_beat, *e[1:]) for e in notes(chords, 1)],
                         [(e[0] / combined.ticks_per_beat, *e[1:]) for e in notes(combined, 1)])
        self.assertEqual({e.channel for e in combined.tracks[1] if not e.is_meta}, {0})
        self.assertEqual({e.channel for e in combined.tracks[2] if not e.is_meta}, {1})
        self.assertEqual(next(e.program for e in combined.tracks[2] if e.type == 'program_change'), 42)
        exported = mido.MidiFile(take['file_path'])
        for actual, expected in zip(notes(combined, 2), notes(exported, 1)):
            self.assertEqual(actual[0] / combined.ticks_per_beat, expected[0] / exported.ticks_per_beat)
            self.assertEqual(actual[1:4], expected[1:4])
        self.assertTrue(Path(mixed['file_path']).is_relative_to(Path(self.store.auditions.name)))
        self.assertEqual(mixed, self.store.audition(AuditionBody(asset_id=self.asset_id, track_id=0, take_id=take['id'])))
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)

    def test_type_zero_selected_chords_and_controllers_only(self):
        midi = chord_example()
        midi.tracks[1].insert(2, mido.Message('control_change', control=64, value=127, channel=0))
        midi.tracks[1].insert(2, mido.Message('program_change', program=73, channel=2))
        midi.tracks[1].insert(3, mido.Message('note_on', note=80, velocity=75, channel=2))
        midi.tracks[1].append(mido.Message('note_off', note=80, channel=2))
        midi.type = 0
        midi.tracks = [mido.merge_tracks(midi.tracks)]
        asset = parse_midi(encoded(midi), 'Type0.mid')
        rendered = mido.MidiFile(file=io.BytesIO(audition_bytes(asset, 1)))
        self.assertEqual({n[2] for n in notes(rendered, 1)}, {80})
        self.assertEqual(next(e.program for e in rendered.tracks[1] if e.type == 'program_change'), 73)
        self.assertFalse(any(e.type == 'control_change' and e.value == 127 for e in rendered.tracks[1]))


if __name__ == '__main__':
    unittest.main()
