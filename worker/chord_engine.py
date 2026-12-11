"""Apply slot-local pitch masks in the pinned MIDI-GPT 0.4.2 sampler."""

from midigpt.inference.engine import InferenceEngine
from midigpt.inference.session import SamplingSession
from midigpt.inference.validation import validate_request


class ChordSamplingSession(SamplingSession):
    def _resolve_step_control(self, step, key):
        if key == "pitch_mask" and len(step.bars_to_generate) == 1:
            track, bar = next(iter(step.bars_to_generate))
            for prompt in self._request.tracks:
                if prompt.id == track:
                    mask = prompt.bar_controls.get(bar, {}).get(key)
                    if mask is not None:
                        return mask
        return super()._resolve_step_control(step, key)


class DesktopEngine(InferenceEngine):
    def session(self, score, request):
        if not any("pitch_mask" in controls for track in request.tracks
                   for controls in track.bar_controls.values()):
            return super().session(score, request)
        request = validate_request(request, score, self._tokenizer._vocab.config(), self._analyzer)
        if self._initial_kv is None:
            self._initial_kv = self._compute_initial_kv()
        return ChordSamplingSession(self, score, request)
