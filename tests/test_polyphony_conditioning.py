"""Validate all three polyphony levels against the pinned encoder; no generation."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'worker'), str(ROOT / 'scripts'), str(ROOT / 'tests')]
from main import AssetStore, PrepareBody, FinishBody
from make_examples import chord_example
from midi_adapter import MidiInputError, generation_payload, parse_midi
from test_midi_adapter import encoded, score_for

MODEL = ROOT / '.build/models/expressive_medium-final.safetensors'


@unittest.skipUnless(MODEL.exists(), 'Pinned model metadata is required for upstream request validation')
class PolyphonyConditioningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from safetensors import safe_open
        from midigpt import _core
        from midigpt.attributes import AttributeAnalyzer
        with safe_open(str(MODEL), framework='pt') as weights:
            cls.encoder = _core.EncoderConfig.from_json(weights.metadata()['encoder_config'])
        cls.analyzer = AttributeAnalyzer.from_config(cls.encoder)

    def validate(self, payload):
        from midigpt import Score
        from midigpt.inference import GenerationRequest
        from midigpt.inference.validation import validate_request
        # Exercise the same dictionary round trip as the upstream HTTP server.
        wire = json.loads(json.dumps(payload))
        request = GenerationRequest.from_dict(wire['request'])
        checked = validate_request(request, Score.from_dict(wire['score']), self.encoder, self.analyzer)
        for key in ('bar_min_polyphony', 'bar_max_polyphony'):
            self.assertEqual(self.analyzer.attribute_levels()[key], 'bar')
            self.assertEqual(self.analyzer.attribute_value_labels()[key][0], '1 voice')
            self.assertEqual(self.analyzer.attribute_value_labels()[key][1], '2 voices')
            self.assertEqual(self.analyzer.attribute_value_labels()[key][2], '3 voices')
        if 'bar_attributes' in wire['request']['tracks'][1]:
            self.assertEqual(len(checked.tracks[1].bar_attributes), len(wire['score']['tracks'][1]['bars']))
        return checked

    def test_one_voice_conditions_every_melody_bar_and_leaves_chords_untargeted(self):
        for bars in (4, 8):
            with self.subTest(bars=bars):
                asset = parse_midi(encoded(chord_example(bars)), 'Chords.mid')
                payload = generation_payload(asset, 0, 42, .9, 8, 3, 'request', 41)
                melody = payload['request']['tracks'][1]
                self.assertEqual(melody['bar_attributes'], {b:{'bar_min_polyphony':0,'bar_max_polyphony':0}
                    for b in range(bars)})
                self.assertNotIn('bar_attributes', payload['request']['tracks'][0])
                self.assertEqual(payload['request']['tracks'][0]['bars'], [])
                self.assertEqual(payload['request']['config']['context_keep'], [0])
                self.assertEqual(melody['attributes'], {'silence_proportion':3})
                self.assertEqual(payload['request']['config']['polyphony_hard_limit'], 1)
                self.validate(payload)

    def test_light_and_fuller_condition_every_bar_without_onset_limit(self):
        for bars in (4, 8):
            for mode, level in (('light', 1), ('poly', 2)):
                with self.subTest(bars=bars, mode=mode):
                    asset = parse_midi(encoded(chord_example(bars)), 'Chords.mid')
                    payload = generation_payload(asset, 0, 42, .9, 8, 3, 'request', 41, mode)
                    self.assertEqual(payload['request']['tracks'][1]['bar_attributes'],
                        {b:{'bar_min_polyphony':0,'bar_max_polyphony':level} for b in range(bars)})
                    self.assertNotIn('bar_attributes', payload['request']['tracks'][0])
                    self.assertEqual(payload['request']['config']['polyphony_hard_limit'], 0)
                    self.validate(payload)

    def test_default_zero_is_independent_of_instrument_and_density_range_is_unchanged(self):
        asset = parse_midi(encoded(chord_example()), 'Chords.mid')
        for instrument in (0, 11, 42, 73):
            payload = generation_payload(asset, 0, instrument, 1, 8, 3, 'request')
            self.assertEqual(payload['request']['tracks'][1]['bar_attributes'],
                {b:{'bar_min_polyphony':0,'bar_max_polyphony':0} for b in range(4)})
            self.assertEqual(payload['request']['config']['polyphony_hard_limit'], 1)
        for mode in ('single', 'light', 'poly'):
            for maximum in (1, 32):
                payload = generation_payload(asset, 0, 42, 1, maximum, 3, 'request', melody=mode)
                self.assertEqual(payload['request']['config']['density_hard_limit'], maximum)
                self.validate(payload)
            for maximum in (0, 33, 64):
                with self.assertRaises(MidiInputError):
                    generation_payload(asset, 0, 42, 1, maximum, 3, 'request', melody=mode)
                with self.assertRaises(ValueError):
                    PrepareBody(asset_id=asset.id, track_id=0, melody=mode, max_notes=maximum)

    def test_remix_inherits_all_three_source_levels_despite_current_selection(self):
        for source_mode, level in (('single', 0), ('light', 1), ('poly', 2)):
            with self.subTest(source_mode=source_mode), tempfile.TemporaryDirectory() as tmp:
                store = AssetStore(Path(tmp))
                self.addCleanup(store.auditions.cleanup)
                imported = store.add(encoded(chord_example()), 'Chords.mid')
                prepared = store.prepare(PrepareBody(asset_id=imported['id'],track_id=0,melody=source_mode))
                source = store.finish(FinishBody(job_id=prepared['job_id'],response={
                    'request_id':prepared['payload']['request_id'],'status':'completed',
                    'score':score_for(store.asset(imported['id'])),'generated_bars':{'1':[0,1,2,3]},'seed':41}))
                self.assertEqual(source['settings']['melody'], source_mode)
                self.assertEqual(source['settings']['melody_polyphony_conditioning'],
                                 {'bar_min_polyphony':0,'bar_max_polyphony':level})
                for mode in ('pitch', 'full'):
                    for current in ('single', 'light', 'poly'):
                        remix = store.prepare(PrepareBody(asset_id=imported['id'],track_id=0,melody=current,
                            source_take_id=source['id'],round=2,mode=mode))
                        payload = remix['payload']
                        target = payload['request']['tracks'][1]
                        self.assertEqual(target['bar_attributes'],
                            {b:{'bar_min_polyphony':0,'bar_max_polyphony':level} for b in range(4)})
                        self.assertEqual(payload['request']['config']['polyphony_hard_limit'], 1 if level == 0 else 0)
                        self.assertEqual(target['controls']['remix']['mode'], mode)
                        self.assertFalse(target['autoregressive'])
                        self.validate(payload)
                        result = store.finish(FinishBody(job_id=remix['job_id'],response={
                            'request_id':payload['request_id'],'status':'completed',
                            'score':score_for(store.asset(imported['id'])),'generated_bars':{'1':[0,1,2,3]},'seed':42}))
                        self.assertEqual(result['settings']['melody'], source_mode)
                        self.assertEqual(result['source_take_id'], source['id'])
                        self.assertEqual(result['settings']['melody_polyphony_conditioning'],
                            {'bar_min_polyphony':0,'bar_max_polyphony':level})

    def test_http_schema_accepts_three_modes_and_rejects_unknown_modes(self):
        asset = parse_midi(encoded(chord_example()), 'Chords.mid')
        for mode in ('single', 'light', 'poly'):
            body = PrepareBody.model_validate_json(json.dumps({'asset_id':asset.id,'track_id':0,'melody':mode}))
            self.assertEqual(body.melody, mode)
        for invalid in ('chords', 'off', '', 1, 3, None):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    PrepareBody(asset_id=asset.id, track_id=0, melody=invalid)
                with self.assertRaises(MidiInputError):
                    generation_payload(asset, 0, 42, 1, 8, 3, 'request', melody=invalid)

    def test_remix_keeps_conditioning_without_adding_duration_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AssetStore(Path(tmp))
            self.addCleanup(store.auditions.cleanup)
            imported = store.add(encoded(chord_example()), 'Chords.mid')
            prepared = store.prepare(PrepareBody(asset_id=imported['id'],track_id=0))
            source = store.finish(FinishBody(job_id=prepared['job_id'],response={
                'request_id':prepared['payload']['request_id'],'status':'completed',
                'score':score_for(store.asset(imported['id'])),'generated_bars':{'1':[0,1,2,3]},'seed':41}))
            self.assertEqual(source['settings']['melody_polyphony_conditioning'],
                             {'bar_min_polyphony':0,'bar_max_polyphony':0})
            for mode in ('pitch','full'):
                payload = store.prepare(PrepareBody(asset_id=imported['id'],track_id=0,melody='poly',
                    source_take_id=source['id'],mode=mode,round=2))['payload']
                target = payload['request']['tracks'][1]
                self.assertFalse(target['autoregressive'])
                self.assertNotIn('attributes', target)
                self.assertEqual(target['controls']['remix']['mode'], mode)
                self.assertEqual(target['bar_attributes'], {b:{'bar_min_polyphony':0,'bar_max_polyphony':0}
                    for b in range(4)})
                self.validate(payload)


if __name__ == '__main__':
    unittest.main()
