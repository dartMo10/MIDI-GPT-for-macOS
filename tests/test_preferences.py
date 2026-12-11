"""Preferences affect audition copies and seed planning, never stored performances."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'worker'), str(ROOT / 'scripts'), str(ROOT / 'tests')]
import mido
from pydantic import ValidationError
from main import AssetStore, AuditionBody, FinishBody, PrepareBody
from midi_adapter import MidiInputError
from make_examples import chord_example
from test_midi_adapter import encoded, score_for


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = AssetStore(Path(tmp.name))
        self.addCleanup(self.store.auditions.cleanup)
        # A supported imported MIDI need not contain an instrument message.
        source = chord_example()
        source.tracks[1] = mido.MidiTrack(e for e in source.tracks[1] if e.type != 'program_change')
        self.original = encoded(source)
        self.asset_id = self.store.add(self.original, 'NoInstrument.mid')['id']
        self.asset = self.store.asset(self.asset_id)

    def prepared(self, **settings):
        return self.store.prepare(PrepareBody(asset_id=self.asset_id, track_id=0, **settings))

    def accepted(self, **settings):
        prepared = self.prepared(**settings)
        return self.store.finish(FinishBody(job_id=prepared['job_id'], response={
            'request_id': prepared['payload']['request_id'], 'status': 'completed',
            'score': score_for(self.asset), 'generated_bars': {'1': [0, 1, 2, 3]},
            'seed': prepared['payload']['request']['config']['seed']}))

    def test_separate_audition_sounds_apply_to_every_take_without_changing_exports(self):
        takes = [self.accepted(instrument=42), self.accepted(instrument=73, take_index=2)]
        for take in takes:
            file = Path(take['file_path'])
            before = file.read_bytes()
            body = AuditionBody(asset_id=self.asset_id, track_id=0, take_id=take['id'],
                                original_instrument=11, takes_instrument=0)
            first = self.store.audition(body)
            combined = mido.MidiFile(first['file_path'])
            programs = [[e.program for e in track if e.type == 'program_change'] for track in combined.tracks]
            self.assertEqual(programs, [[], [11], [0]])
            self.assertEqual(file.read_bytes(), before)
            self.assertEqual(next(e.program for e in mido.MidiFile(file).tracks[1] if e.type == 'program_change'),
                             take['settings']['instrument'])
            second = self.store.audition(body.model_copy(update={'original_instrument':42,'takes_instrument':73}))
            self.assertNotEqual(first['file_path'], second['file_path'])
            self.assertEqual(self.store.asset(self.asset_id).original, self.original)
        original = self.store.audition(AuditionBody(asset_id=self.asset_id, track_id=0,
                                                  original_instrument=42, takes_instrument=11))
        only_chords = mido.MidiFile(original['file_path'])
        self.assertEqual(len(only_chords.tracks), 2)
        self.assertEqual([e.program for e in only_chords.tracks[1] if e.type=='program_change'], [42])

    def test_audition_override_replaces_source_bank_and_program_messages(self):
        source = chord_example()
        source.tracks[1].insert(1, mido.Message('control_change', control=0, value=8, time=7))
        source.tracks[1].insert(2, mido.Message('control_change', control=32, value=2))
        next(e for e in source.tracks[1] if e.type == 'note_off' and e.time > 0).time -= 7
        imported = self.store.add(encoded(source), 'OtherBank.mid')
        playback = self.store.audition(AuditionBody(asset_id=imported['id'],track_id=0,original_instrument=11))
        events = mido.MidiFile(playback['file_path']).tracks[1]
        self.assertEqual([(e.control,e.value) for e in events if e.type=='control_change' and e.control in (0,32)],
                         [(0,0),(32,0)])
        self.assertEqual([e.program for e in events if e.type=='program_change'],[11])
        elapsed=0
        for e in events:
            elapsed+=e.time
            if e.type=='note_on':
                self.assertEqual(elapsed,7)
                break

    def test_fixed_seed_repeats_a_batch_with_distinct_take_seeds_and_records_policy(self):
        def planned():
            return [self.prepared(seed_mode='fixed',base_seed=1234,round=r,take_index=i)
                    for r,i in [(1,1),(1,2),(2,1),(2,2)]]
        first = [p['payload']['request']['config']['seed'] for p in planned()]
        second = [p['payload']['request']['config']['seed'] for p in planned()]
        self.assertEqual(first,[1234,1235,1238,1239])
        self.assertEqual(first,second)
        self.assertEqual(len(set(first)),4)
        take = self.accepted(seed_mode='fixed',base_seed=1234)
        self.assertEqual((take['seed'],take['settings']['seed_mode'],take['settings']['base_seed']),
                         (1234,'fixed',1234))
        self.assertEqual(json.loads(Path(take['file_path']).with_suffix('.json').read_text()),take)
        for index in (1,2):
            p = self.prepared(source_take_id=take['id'],strategy='fan',round=2,take_index=index,
                              seed_mode='fixed',base_seed=77)
            self.assertEqual(p['payload']['request']['config']['seed'],80+index)

    def test_seed_boundary_random_mode_and_legacy_explicit_seed(self):
        p = self.prepared(seed_mode='fixed',base_seed=2**31-1,take_index=2)
        self.assertEqual(p['payload']['request']['config']['seed'],0)
        with patch('main.secrets.randbelow',side_effect=[55,56]):
            seeds=[self.prepared()['payload']['request']['config']['seed'] for _ in range(2)]
        self.assertEqual(seeds,[55,56])
        self.assertEqual(self.prepared(seed=99)['payload']['request']['config']['seed'],99)
        with self.assertRaisesRegex(MidiInputError,'fixed seed'):
            self.prepared(seed_mode='fixed')
        for changes in ({'base_seed':-1},{'base_seed':2**31},{'seed_mode':'bad'}):
            with self.assertRaises(ValidationError):
                self.prepared(**changes)
        with self.assertRaises(ValidationError):
            AuditionBody(asset_id=self.asset_id,track_id=0,original_instrument=128)


if __name__=='__main__':
    unittest.main()
