"""Validate the packaged worker's remix lineage and audition MIDI; no DAW or listening claim."""
import argparse
import concurrent.futures
import hashlib
import io
import json
import os
import secrets
import selectors
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
import mido

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--model", type=Path, default=ROOT / '.build/models/expressive_medium-final.safetensors')
args = parser.parse_args()
APP = ROOT / 'dist/MIDI GPT for macOS.app/Contents/Resources'
DATA = ROOT / '.build' / ('iteration-validation-' + uuid.uuid4().hex[:8])
DATA.mkdir()
TOKEN = secrets.token_hex(32)
REPORT = {'app': str(APP.parent.parent), 'workflows': [], 'playback': [], 'listening_quality': 'Developer acceptance pending'}
port = None


def call(path, body=None, raw=False, method=None):
    data = body if raw else json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, method=method,
        headers={'X-MIDIGPT-Token': TOKEN, 'Content-Type': 'audio/midi' if raw else 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=650) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(exc.read().decode()) from exc


def note_events(path):
    midi = mido.MidiFile(path)
    tick, starts, result = 0, {}, []
    for event in midi.tracks[1]:
        tick += event.time
        if event.type == 'note_on' and event.velocity > 0:
            assert event.note not in starts
            starts[event.note] = (tick, event.velocity)
        elif event.type == 'note_off' or event.type == 'note_on' and event.velocity == 0:
            onset, velocity = starts.pop(event.note)
            assert tick > onset
            result.append((onset, event.note, tick-onset, velocity))
    assert not starts and result
    return sorted(result), midi.ticks_per_beat


def make(asset, round, index, source=None, mode='pitch', strategy='chain', instrument=0, amount=.3):
    body = {'asset_id': asset['id'], 'track_id': asset['selected_track'], 'round': round,
            'take_index': index, 'instrument': instrument, 'amount': amount,
            'mode': mode, 'strategy': strategy}
    if source:
        body['source_take_id'] = source['id']
    prepared = call('/app/prepare', body)
    start = time.monotonic()
    response = call('/generate', prepared['payload'])
    assert response['status'] == 'completed', response
    take = call('/app/finish', {'job_id': prepared['job_id'], 'response': response})
    assert take['name'] == f'{round}{chr(64+index)}'
    assert isinstance(take['seed'], int) and take['seed'] >= 0
    assert json.loads(Path(take['file_path']).with_suffix('.json').read_text()) == take
    events, ppq = note_events(take['file_path'])
    if source:
        old, old_ppq = note_events(source['file_path'])
        assert len(events) == len(old), 'remix changed note count'
        assert [n[0]/ppq for n in events] == [n[0]/old_ppq for n in old], 'remix changed onset rhythm'
        assert take['source_take_id'] == source['id'] and take['source_name'] == source['name']
        assert take['settings']['instrument'] == source['settings']['instrument']
    REPORT['workflows'].append({'name': take['name'], 'id': take['id'], 'source': take['source_name'],
        'strategy': strategy, 'mode': take['mode'], 'amount': take['amount'],
        'instrument': take['settings']['instrument'], 'bars': take['stats']['bars'],
        'notes': len(events), 'seed': take['seed'], 'seconds': round_time(time.monotonic()-start)})
    print(json.dumps(REPORT['workflows'][-1]), flush=True)
    return take


def round_time(value):
    return round(value, 2)


def playback(asset, take=None):
    paths = [DATA / asset['id'] / 'Original.mid']
    if take:
        paths.append(Path(take['file_path']))
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    body = {'asset_id': asset['id'], 'track_id': asset['selected_track']}
    if take:
        body['take_id'] = take['id']
    result = call('/app/audition', body)
    midi = mido.MidiFile(result['file_path'])
    assert len(midi.tracks) == (3 if take else 2)
    assert {e.channel for e in midi.tracks[1] if not e.is_meta} == {0}
    if take:
        assert {e.channel for e in midi.tracks[2] if not e.is_meta} == {1}
        assert next(e.program for e in midi.tracks[2] if e.type == 'program_change') == take['settings']['instrument']
    assert all(hashlib.sha256(p.read_bytes()).hexdigest() == h for p,h in before.items())
    assert not Path(result['file_path']).is_relative_to(DATA)
    REPORT['playback'].append({'take': take['name'] if take else 'Original',
        'instrument': take['settings']['instrument'] if take else None, 'tracks': len(midi.tracks),
        'source_and_export_unchanged': True, 'temporary': True, 'file': result['file_path']})


with (DATA / 'worker.log').open('w') as errors:
    child = subprocess.Popen([str(APP / 'Worker/midigpt-worker'), '--model',
        str(args.model.absolute()), '--data-root', str(DATA),
        '--parent-pid', str(os.getpid())], stdout=subprocess.PIPE, stderr=errors, text=True,
        env={'PATH':'/usr/bin:/bin', 'HOME':str(Path.home()), 'MIDIGPT_APP_TOKEN':TOKEN,
             'HF_HUB_OFFLINE':'1', 'PYTHONNOUSERSITE':'1', 'OMP_NUM_THREADS':'4'})
    try:
        selector = selectors.DefaultSelector()
        selector.register(child.stdout, selectors.EVENT_READ)
        deadline = time.monotonic()+90
        while time.monotonic() < deadline and child.poll() is None:
            if not selector.select(.2):
                continue
            line = child.stdout.readline()
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get('event') == 'error':
                raise RuntimeError(message.get('message'))
            if message.get('event') == 'ready':
                port = message['port']; break
        assert port, 'worker not ready'
        for _ in range(40):
            try:
                call('/health', method='GET'); break
            except Exception:
                time.sleep(.1)
        else:
            raise AssertionError('worker not reachable')
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{port}/health')
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError('session token not enforced')
        REPORT['private_session_enforced'] = True
        info = call('/info', method='GET')
        assert '"supports_remix": true' in json.dumps(info)
        source = ROOT / 'Examples/Evening_Chords_4_Bars.mid'
        original = source.read_bytes()
        asset = call('/app/import?filename=Chords.mid', original, raw=True)
        a = make(asset, 1, 1)
        b = make(asset, 1, 2, a)
        c = make(asset, 2, 1, b, mode='full')
        d = make(asset, 2, 2, c, mode='full')
        e = make(asset, 3, 1, b, strategy='fan')
        f = make(asset, 3, 2, b, strategy='fan')
        assert e['source_take_id'] == f['source_take_id'] == b['id']
        playback(asset)
        playback(asset, d)
        for instrument,bars in [(42,4),(73,8),(11,4)]:
            src = ROOT / f'Examples/Evening_Chords_{bars}_Bars.mid'
            other = call('/app/import?filename=' + urllib.parse.quote(src.name), src.read_bytes(), raw=True)
            if bars == 8:
                cancel_asset = other
            take = make(other, 1, 1, instrument=instrument)
            playback(other, take)
        # Cancellation of a deliberately dense eight-bar request, while keeping
        # all previously accepted takes and original bytes unchanged.
        prep = call('/app/prepare', {'asset_id': cancel_asset['id'], 'track_id': 0,
            'max_notes':32, 'silence':0, 'round':2, 'take_index':1})
        request_id = prep['payload']['request_id']
        with concurrent.futures.ThreadPoolExecutor() as pool:
            future = pool.submit(call, '/generate', prep['payload'])
            cancelled = False
            for _ in range(40):
                if future.done():
                    break
                try:
                    cancel = call(f'/generate/{request_id}/cancel', {})
                    cancelled = True; break
                except RuntimeError:
                    time.sleep(.025)
            result = future.result(timeout=60)
        assert result['status'] == 'cancelled', result['status']
        REPORT['cancellation'] = {'status':result['status'], 'completed_takes_retained':all(
            Path(t['file_path']).exists() for t in (a,b,c,d,e,f)), 'request_accepted':cancelled}
        assert source.read_bytes() == original
        assert (DATA / asset['id'] / 'Original.mid').read_bytes() == original
        REPORT['original_unchanged'] = True
        REPORT['status'] = 'passed'
    except Exception as exc:
        REPORT['status'] = 'failed'
        REPORT['error'] = str(exc)
        raise
    finally:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill(); child.wait()
        (ROOT / '.build/iteration-validation.json').write_text(json.dumps(REPORT, indent=2))
        print('Report: .build/iteration-validation.json', flush=True)
