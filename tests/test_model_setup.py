import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from huggingface_hub.errors import GatedRepoError, LocalEntryNotFoundError
from httpx2 import Request, Response

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'worker'))
import model_setup


class ModelSetupTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / model_setup.FILENAME
        self.weights = b'approved model bytes'
        self.path.write_bytes(self.weights)
        self.enterContext(patch.object(model_setup, 'SIZE', len(self.weights)))
        self.enterContext(patch.object(model_setup, 'SHA256', hashlib.sha256(self.weights).hexdigest()))
        self.hub = self.enterContext(patch('huggingface_hub.hf_hub_download'))
        self.hub.side_effect = LocalEntryNotFoundError('empty cache')
        self.saved = self.enterContext(patch('huggingface_hub.get_token', return_value=None))

    def events(self, mode, path=None, token=''):
        with patch('sys.stdin', io.StringIO(token)), contextlib.redirect_stdout(io.StringIO()) as output:
            model_setup.setup_model(mode, str(path) if path else None)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_valid_selected_model_works_without_hub_lookup(self):
        blob = self.path.with_name('extensionless-cache-blob')
        self.path.rename(blob)
        self.path.symlink_to(blob)
        self.assertEqual(self.events('file', self.path), [{'event': 'model_ready', 'path': str(self.path)}])
        self.hub.assert_not_called()

    def test_wrong_selected_model_is_rejected(self):
        self.path.write_bytes(b'x' * len(self.weights))
        self.assertEqual(self.events('file', self.path)[-1]['event'], 'setup_error')
        self.hub.assert_not_called()

    def test_newer_cached_snapshot_with_same_weights_is_reused_offline(self):
        self.hub.side_effect = [LocalEntryNotFoundError('missing pinned revision'), str(self.path)]
        self.assertEqual(self.events('check')[-1]['event'], 'model_ready')
        self.assertEqual([call.kwargs['revision'] for call in self.hub.call_args_list], [model_setup.REVISION, 'main'])
        self.assertTrue(all(call.kwargs['local_files_only'] for call in self.hub.call_args_list))
        self.saved.assert_not_called()

    def test_missing_cache_and_no_token_do_not_start_download(self):
        self.assertEqual(self.events('check')[-1]['event'], 'model_missing')
        self.assertEqual(self.events('download')[-1]['event'], 'model_access')
        self.assertTrue(all(call.kwargs['local_files_only'] for call in self.hub.call_args_list))

    def test_download_can_reuse_saved_access_and_reports_progress(self):
        def fetch(*_args, **options):
            if options.get('local_files_only'):
                raise LocalEntryNotFoundError('empty cache')
            with options['tqdm_class'](total=10, mininterval=0) as progress:
                progress.update(5)
                progress.update(5)
            return str(self.path)

        self.saved.return_value = 'test-saved-token'
        self.hub.side_effect = fetch
        events = self.events('download')
        self.assertIn({'event': 'download_progress', 'fraction': 0.5}, events)
        self.assertEqual([event['event'] for event in events[-2:]], ['model_verifying', 'model_ready'])
        self.assertEqual(self.hub.call_args.kwargs['revision'], model_setup.REVISION)
        self.assertEqual(self.hub.call_args.kwargs['endpoint'], model_setup.HUB)
        self.assertEqual(self.hub.call_args.kwargs['token'], 'test-saved-token')
        self.assertNotIn('test-saved-token', json.dumps(events))

    def test_denied_access_is_actionable_and_hides_the_token(self):
        missing = LocalEntryNotFoundError('empty cache')
        response = Response(403, request=Request('GET', model_setup.HUB))
        self.hub.side_effect = [missing, missing, GatedRepoError('test-token in server message', response=response)]
        events = self.events('download', token='test-token')
        self.assertEqual(events[-1]['event'], 'model_access')
        self.saved.assert_not_called()
        self.assertNotIn('test-token', json.dumps(events))

    def test_retry_recovers_from_interruption_and_rejects_bad_download(self):
        missing = LocalEntryNotFoundError('empty cache')
        self.hub.side_effect = [missing, missing, OSError('interrupted'), missing, missing, str(self.path)]
        self.assertEqual(self.events('download', token='test-token')[-1]['event'], 'setup_error')
        self.path.write_bytes(b'x' * len(self.weights))
        events = self.events('download', token='test-token')
        self.assertEqual(events[-1]['event'], 'setup_error')
        self.assertIn('verification', events[-1]['message'])
