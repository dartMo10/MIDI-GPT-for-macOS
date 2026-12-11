"""Plan triads, request MIDI-GPT infill and validate the exported chord part."""

from __future__ import annotations

import copy
import itertools
import math
import random
from collections import Counter
from dataclasses import dataclass

from midi_adapter import MidiAsset, MidiInputError, SourceTrack, generation_payload, melody_bytes, parse_midi

MAJOR_PROFILE = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
MINOR_PROFILE = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
MAJOR_KEYS = ("C", "D♭", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B")
MINOR_KEYS = ("C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "G♯", "A", "B♭", "B")
LETTERS = dict(zip("CDEFGAB", (0, 2, 4, 5, 7, 9, 11)))
SHARPS = ("C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B")
FLATS = ("C", "D♭", "D", "E♭", "E", "F", "G♭", "G", "A♭", "A", "B♭", "B")
SCALES = ((0, 2, 4, 5, 7, 9, 11), (0, 2, 3, 5, 7, 8, 10))
STYLES = {"sustained": ((4, 5), (3, 4)), "rhythmic": ((2, 3), (1, 3))}


@dataclass(frozen=True)
class Key:
    root: int
    minor: bool

    @property
    def name(self):
        names = MINOR_KEYS if self.minor else MAJOR_KEYS
        return f"{names[self.root]} {'minor' if self.minor else 'major'}"

    def spell(self, root):
        tonic = self.name.split()[0]
        scale = SCALES[self.minor]
        offset = (root - self.root) % 12
        if offset in scale:
            letters = tuple(LETTERS)
            letter = letters[(letters.index(tonic[0]) + scale.index(offset)) % 7]
            accidental = (root - LETTERS[letter] + 6) % 12 - 6
            return letter + ("♯" * accidental if accidental >= 0 else "♭" * -accidental)
        # Spell common borrowed degrees as lowered III, VI and VII.
        if (not self.minor and offset in (3, 8, 10)) or (self.minor and offset == 1):
            diatonic = self.spell((root + 1) % 12)
            return diatonic.removesuffix("♯") if diatonic.endswith("♯") else diatonic + "♭"
        flats = "♭" in tonic or (self.minor and self.root in (0, 2, 5, 7)) or (not self.minor and self.root == 5)
        return (FLATS if flats else SHARPS)[root]


@dataclass(frozen=True)
class Triad:
    root: int
    minor: bool = False

    @property
    def tones(self):
        return frozenset((self.root, (self.root + (3 if self.minor else 4)) % 12, (self.root + 7) % 12))

    def name(self, key):
        return key.spell(self.root) + ("m" if self.minor else "")


def detect_key(track: SourceTrack) -> Key:
    weights = [0] * 12
    for note in track.notes:
        weights[note.pitch % 12] += note.duration
    # Pearson correlation with each rotation of both Krumhansl–Schmuckler profiles.
    matches = ((math.fsum(weights[(root + degree) % 12] * (value - mean) / norm
                          for degree, value in enumerate(profile)), Key(root, bool(minor)))
               for minor, profile in enumerate((MAJOR_PROFILE, MINOR_PROFILE))
               for mean in (sum(profile) / 12,)
               for norm in (math.sqrt(sum((value - mean) ** 2 for value in profile)),)
               for root in range(12))
    return max(matches, key=lambda pair: pair[0])[1]


def onset_counts(tracks):
    onsets = {}
    for track in tracks:
        for note in track.notes:
            onsets.setdefault(note.onset, set()).add(note.pitch)
    return tuple(map(len, onsets.values()))


def reference_info(asset, kind=None):
    onsets = onset_counts(asset.tracks)
    kind = kind or ("chords" if sum(count >= 3 for count in onsets) * 2 > len(onsets) else "melody")

    def melody_rank(track):
        counts = onset_counts((track,))
        return (sum(count == 1 for count in counts) / len(counts), len(counts))

    return {
        "detected_type": kind,
        "melody_track": max(asset.tracks, key=melody_rank).id,
        "detected_keys": {track.id: detect_key(track).name for track in asset.tracks},
    }


def strong_beats(asset, track, per_bar):
    """Duration-weight notes sounding on beats 1 and 3, including early/late attacks."""
    slot_ticks = 4 * asset.ppq // per_bar
    weights = [Counter() for _ in range(asset.bars * per_bar)]
    beats = [beat * asset.ppq for beat in range(0, asset.bars * 4, 2)]
    for note in track.notes:
        end = note.onset + note.duration
        for beat in beats:
            slot = beat // slot_ticks
            if note.onset <= beat + asset.ppq // 8 and end > beat:
                duration = min(end, (slot + 1) * slot_ticks) - max(note.onset, beat)
                if duration > 0:
                    weights[slot][note.pitch % 12] += duration / asset.ppq
    return weights


def available_chords(key, complexity):
    if key.minor:
        degrees = [(0, 1), (5, 1), (7, 1), (7, 0), (8, 0), (3, 0)]
        moderate = [(10, 0)]  # ii° is outside the supported vocabulary.
        colorful = [(2, 0), (5, 0), (10, 1), (3, 1), (1, 0)]
    else:
        degrees = [(0, 0), (5, 0), (7, 0), (9, 1)]
        moderate = [(2, 1), (4, 1)]  # vii° is outside the supported vocabulary.
        colorful = [(3, 0), (8, 0), (10, 0), (2, 0), (5, 1), (9, 0), (4, 0)]
    if complexity != "simple":
        degrees += moderate
    if complexity == "colorful":
        degrees += colorful
    return [Triad((key.root + degree) % 12, bool(minor)) for degree, minor in degrees]


def clash_cost(melody, tones):
    return sum(weight for pitch, weight in melody.items() if pitch not in tones
               and ((pitch - 1) % 12 in tones or (pitch + 1) % 12 in tones))


def slot_choices(key, settings, weights):
    choices = available_chords(key, settings["complexity"])
    tonic = Triad(key.root, key.minor)
    cadence = {Triad((key.root + 5) % 12, key.minor), Triad((key.root + 7) % 12)}
    slots = []
    for index, melody in enumerate(weights):
        eligible = choices
        if settings["ending"] == "resolve":
            if index == len(weights) - 1:
                eligible = [tonic]
            if index == len(weights) - 2:
                eligible = [chord for chord in choices if chord in cadence]
        elif index == len(weights) - 1:
            eligible = [chord for chord in choices if chord in cadence]
        slots.append([(chord, set(melody) <= chord.tones,
                       sum(w for pc, w in melody.items() if pc not in chord.tones)
                       + 0.65 * clash_cost(melody, chord.tones)) for chord in eligible])
    return slots


def choose_chord(choices, rng, previous=None, exclude=None):
    candidates = [(chord, match, score) for chord, match, score in choices if chord != exclude]
    choices = ([(chord, score) for chord, match, score in candidates if match]
               or [(chord, score) for chord, _, score in candidates])
    best = min(score for _, score in choices)
    # Prefer the strongest melody fit while allowing nearby alternatives.
    shortlist = [(chord, score) for chord, score in choices if score < best + 2.5]
    return rng.choices([chord for chord, _ in shortlist],
                       [math.exp(-(score - best) * 2) * (0.7 if chord == previous else 1)
                        for chord, score in shortlist])[0]


def plan_chords(key, settings, weights, source=None, prior=()):
    options = slot_choices(key, settings, weights)
    rng = random.Random(settings["seed"])
    if source is None:
        plan = []
        for choices in options:
            plan.append(choose_chord(choices, rng, plan[-1] if plan else None))
        if tuple(plan) not in prior:
            return plan
    else:
        plan = list(source)
        if not settings["vary_chords"]:
            return plan
    eligible = [index for index, choices in enumerate(options) if len(choices) > 1]
    count = max(1, math.floor(settings["amount"] * len(options) + 0.5)) if source else 1
    for index in rng.sample(eligible, min(count, len(eligible))):
        plan[index] = choose_chord(options[index], rng, exclude=plan[index])
    if source is None and tuple(plan) in prior:
        # Find a unique nearby alternative when several fresh takes had the same best fit.
        for index in eligible:
            for chord, _, _ in options[index]:
                alternative = plan[:index] + [chord] + plan[index + 1:]
                if tuple(alternative) not in prior:
                    return alternative
    return plan


def slot_bars(notes, asset, per_bar, *, split_sustains=False):
    span = asset.ppq * 4 // per_bar
    slots = [{"notes": [], "ts_numerator": 4 // per_bar, "ts_denominator": 4, "future": False}
             for _ in range(asset.bars * per_bar)]
    for note in notes:
        start, duration = note.onset, note.duration
        while duration > 0 and start < len(slots) * span:
            index, onset = divmod(start, span)
            length = min(duration, span - onset)
            slots[index]["notes"].append({"pitch": note.pitch, "velocity": note.velocity, "onset_ticks": onset,
                                         "duration_ticks": length if split_sustains else duration, "delta": 0})
            if not split_sustains:
                break
            start += length
            duration -= length
    return slots


def make_payload(asset, settings, request_id, plan, source=None):
    per_bar = settings["chords_per_bar"]
    payload = generation_payload(asset, settings["track_id"], settings["instrument"],
                                 settings["temperature"], 32, 0, request_id, settings["seed"])
    score = payload["score"]
    # Split the engine score into 2/4 slots when needed. Only the derived prompt
    # is segmented; the original notes and exported 4/4 meter are preserved.
    if per_bar == 2:
        score["tracks"][0]["bars"] = slot_bars(asset.tracks[settings["track_id"]].notes, asset, per_bar,
                                              split_sustains=True)
    source_slots = slot_bars(parse_midi(source, "Chord take.mid").tracks[0].notes, asset, per_bar) if source else None
    if source_slots:
        score["tracks"][1]["bars"] = copy.deepcopy(source_slots)
    else:
        # Infill hides the slot being sampled. Give it neighboring harmony
        # to condition on instead of an accompaniment track full of rests.
        span = asset.ppq * 4 // per_bar
        score["tracks"][1]["bars"] = slot_bars((), asset, per_bar)
        for index, (bar, chord) in enumerate(zip(score["tracks"][1]["bars"], plan)):
            bar["notes"] = complete_slot([], chord, settings, span, index)
    target = payload["request"]["tracks"][1]
    voicing = settings["voicing"] - 1  # The checkpoint indexes voices from zero.
    minimum, maximum = STYLES[settings["style"]][per_bar - 1]
    target.update(bars=list(range(len(plan))), autoregressive=False,
                  attributes={"min_note_duration": minimum, "max_note_duration": maximum},
                  bar_attributes={i: {"bar_min_polyphony": voicing, "bar_max_polyphony": voicing}
                                  for i in range(len(plan))},
                  bar_controls={i: {"pitch_mask": {"pitch_classes": sorted(chord.tones)}}
                                for i, chord in enumerate(plan)})
    if source_slots:
        # The remix engine can hard-lock source pitches. Revoice changed
        # chords onto their new triad first so locked pitches obey the mask.
        for bar, chord in zip(score["tracks"][1]["bars"], plan):
            _fit_remix_pitches(bar["notes"], chord, settings["seed"])
        target["controls"] = {"remix": {"amount": settings["amount"], "mode": settings["mode"]}}
        payload["request"]["controls"]["microtiming"] = False
    payload["request"]["config"].update(model_dim=min(len(plan), 8), bars_per_step=1, max_attempts=1,
        silence_check=False, density_hard_limit=0, polyphony_hard_limit=settings["voicing"])
    return payload, source_slots


def _fit_remix_pitches(notes, chord, seed):
    """Project only a changed chord onto safe pitches before remix locks them."""
    if {note["pitch"] % 12 for note in notes} == chord.tones:
        return
    for group in _onset_groups(notes):
        pitches = _voicing(chord, [note["pitch"] for note in group], len(group), seed)
        for note, pitch in zip(group, pitches):
            note["pitch"] = pitch
    _ensure_tones(notes, chord)


def _onset_groups(notes):
    return [list(group) for _, group in itertools.groupby(
        sorted(notes, key=lambda note: (note["onset_ticks"], note["pitch"])), key=lambda note: note["onset_ticks"])]


def _voicing(chord, hints, count, seed):
    options = [pitch for pitch in range(128) if pitch % 12 in chord.tones]
    center = sum(hints) / len(hints) if hints else 55 + seed % 9
    nearby = sorted(sorted(options, key=lambda pitch: abs(pitch - center))[:max(count + 2, 8)])
    if count > 5:
        return sorted(sorted(options, key=lambda pitch: abs(pitch - center))[:count])
    return min((group for group in itertools.combinations(nearby, count)
                if len({pitch % 12 for pitch in group}) == min(count, 3)),
               key=lambda group: sum(abs(pitch - hint) for pitch, hint in zip(group, hints))
               + abs(sum(group) / len(group) - center) + (group[-1] - group[0]) * .15)


def _ensure_tones(notes, chord):
    counts = Counter(note["pitch"] % 12 for note in notes)
    for tone in sorted(chord.tones - counts.keys()):
        for note in reversed(notes):
            old_tone = note["pitch"] % 12
            if counts[old_tone] > 1:
                note["pitch"] = min((pitch for pitch in range(tone, 128, 12)),
                                    key=lambda pitch: abs(pitch - note["pitch"]))
                counts[old_tone] -= 1
                break


def candidate_slots(score, asset, settings, source_slots):
    ppq = int(score["resolution"])
    bars = score["tracks"][1]["bars"]
    per_bar = settings["chords_per_bar"]
    span = asset.ppq * 4 // per_bar
    if ppq <= 0 or len(bars) != asset.bars * per_bar:
        raise ValueError("Incomplete generated score")
    slots = []
    for index, bar in enumerate(bars):
        notes = []
        source = source_slots[index]["notes"] if source_slots else None
        raw_notes = sorted(bar["notes"], key=lambda note: (note["onset_ticks"], note["pitch"]))
        if source is not None and len(source) != len(raw_notes):
            slots.append([])
            continue
        for offset, raw in enumerate(raw_notes):
            onset = min(span - 1, max(0, round(raw["onset_ticks"] * asset.ppq / ppq)))
            duration = max(1, round(raw["duration_ticks"] * asset.ppq / ppq))
            pitch, velocity = int(raw["pitch"]), int(raw["velocity"])
            if not (0 <= pitch <= 127 and 1 <= velocity <= 127):
                continue
            if source is not None:
                original = source[offset]
                onset, velocity = original["onset_ticks"], original["velocity"]
                if settings["mode"] == "pitch":
                    duration = original["duration_ticks"]
            notes.append({"onset_ticks": onset, "duration_ticks": min(duration, span - onset),
                          "pitch": pitch, "velocity": velocity, "delta": 0})
        slots.append(notes)
    return slots


def _pitches(notes):
    return frozenset(note["pitch"] % 12 for note in notes)


def matches(notes, chord):
    return (_pitches(notes) == chord.tones
            and len({(note["onset_ticks"], note["pitch"]) for note in notes}) == len(notes))


def complete_slot(notes, chord, settings, span, index, source=None):
    """Use a played triad if the single retry still misses a chord tone."""
    seed = settings["seed"] + index
    if source is not None:
        repaired = copy.deepcopy(source)
        for group in _onset_groups(repaired):
            hints = [note["pitch"] for note in group]
            model_hints = [note["pitch"] for note in notes if note["onset_ticks"] == group[0]["onset_ticks"]]
            if len(model_hints) == len(group):
                hints = model_hints
            elif seed % 2:
                hints = [min(127, pitch + 3) for pitch in hints]
            for note, pitch in zip(group, _voicing(chord, hints, len(group), seed)):
                note["pitch"] = pitch
        _ensure_tones(repaired, chord)
        return repaired
    hints = sorted({note["pitch"] for note in notes})
    sounding = _voicing(chord, hints, settings["voicing"], seed)
    starts = sorted({note["onset_ticks"] for note in notes if note["onset_ticks"] < span * 3 // 4})
    if settings["style"] == "sustained":
        rhythm = (min(starts[0], span // 4),) if starts else (0,)
    else:
        rhythm = tuple(starts[:4]) or (0, span // 2)
    return [{"pitch": pitch, "velocity": 67 + (seed + pitch) % 12, "onset_ticks": start,
             "duration_ticks": max(1, span - start if settings["style"] == "sustained"
                                   else min(span - start, span * 3 // 8)), "delta": 0}
            for start in rhythm for pitch in sounding]


def export_chords(asset, slots, settings):
    per_bar = settings["chords_per_bar"]
    bars = slot_bars((), asset, 1)
    for slot, notes in enumerate(slots):
        offset = (slot % per_bar) * asset.ppq * 4 // per_bar
        bars[slot // per_bar]["notes"].extend(
            dict(note, onset_ticks=note["onset_ticks"] + offset) for note in notes)
    score = {"resolution": asset.ppq, "tracks": [{}, {"track_type": "melodic", "bars": bars}]}
    return melody_bytes(asset, score, settings["instrument"], float("inf"), track_name="Generated chords")
