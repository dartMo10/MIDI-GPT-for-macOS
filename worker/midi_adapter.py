"""Lossless source retention and narrow MIDI-GPT score/export adaptation.

The engine receives a derived note score. Original MIDI bytes never pass through
its writer. The initial contract is PPQ SMF 0/1, four/eight 4/4 bars, one tempo.
"""

from __future__ import annotations

import hashlib
import copy
import io
import math
import re
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import mido

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_SOURCE_NOTES = 10000
INSTRUMENTS = {0: "Acoustic piano", 11: "Vibraphone", 42: "Cello", 73: "Flute"}


class MidiInputError(ValueError):
    pass


@dataclass(frozen=True)
class SourceNote:
    pitch: int
    velocity: int
    onset: int
    duration: int


@dataclass(frozen=True)
class SourceTrack:
    id: int
    name: str
    program: int
    channel: int
    notes: tuple[SourceNote, ...]
    chord_score: int
    midi_track_index: int = 0


@dataclass(frozen=True)
class MidiAsset:
    id: str
    filename: str
    sha256: str
    original: bytes
    ppq: int
    tempo: int
    bars: int
    tracks: tuple[SourceTrack, ...]
    warnings: tuple[str, ...]

    def summary(self) -> dict:
        return {
            "id": self.id,
            "filename": self.filename,
            "sha256": self.sha256,
            "bars": self.bars,
            "tempo_bpm": round(mido.tempo2bpm(self.tempo), 2),
            "time_signature": "4/4",
            "ppq": self.ppq,
            "tracks": [
                {"id": t.id, "name": t.name, "program": t.program,
                 "channel": t.channel + 1, "note_count": len(t.notes),
                 "notes": [{"start": n.onset / self.ppq, "length": n.duration / self.ppq,
                            "pitch": n.pitch} for n in t.notes]}
                for t in self.tracks
            ],
            "selected_track": max(self.tracks, key=lambda t: t.chord_score).id,
            "warnings": list(self.warnings),
        }


def parse_midi(data: bytes, filename: str) -> MidiAsset:
    if not data or len(data) > MAX_INPUT_BYTES:
        raise MidiInputError("Choose a MIDI file smaller than 10 MB.")
    try:
        midi = mido.MidiFile(file=io.BytesIO(data), clip=False)
    except (EOFError, OSError, ValueError, TypeError, IndexError) as exc:
        raise MidiInputError("This file could not be read as standard MIDI.") from exc
    if midi.type not in (0, 1) or midi.ticks_per_beat <= 0:
        raise MidiInputError("Use a PPQ-timed MIDI type 0 or type 1 file. SMPTE and type 2 are not supported.")

    tempo_events = []
    song_end = 0
    result = []
    warnings = set()
    count = 0
    for track_index, track in enumerate(midi.tracks):
        tick = 0
        name = next((m.name for m in track if m.type == "track_name"), f"Track {track_index + 1}")
        active = defaultdict(deque)
        programs = defaultdict(int)
        used_programs = defaultdict(set)
        notes = defaultdict(list)
        for msg in track:
            tick += msg.time
            if tick < 0:
                raise MidiInputError("Negative MIDI event times are not supported.")
            if msg.type == "set_tempo":
                if msg.tempo <= 0:
                    raise MidiInputError("The MIDI tempo is invalid.")
                tempo_events.append((tick, msg.tempo))
            elif msg.type == "time_signature":
                if (msg.numerator, msg.denominator) != (4, 4):
                    raise MidiInputError("This prototype supports 4/4 only. Export four or eight complete 4/4 bars.")
            elif msg.type == "program_change":
                programs[msg.channel] = msg.program
            elif msg.type == "note_on" and msg.velocity > 0:
                active[(msg.channel, msg.note)].append((tick, msg.velocity))
                used_programs[msg.channel].add(programs[msg.channel])
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                key = (msg.channel, msg.note)
                if not active[key]:
                    raise MidiInputError("The MIDI contains unmatched note-off events. Re-export the MIDI from the DAW.")
                start, velocity = active[key].popleft()
                if tick <= start:
                    raise MidiInputError("The MIDI contains a zero-length note. Remove it before importing.")
                notes[msg.channel].append(SourceNote(msg.note, velocity, start, tick - start))
                count += 1
                if count > MAX_SOURCE_NOTES:
                    raise MidiInputError("This MIDI is too dense for the prototype. Export a simpler chord part.")
            elif msg.type in ("control_change", "pitchwheel", "aftertouch", "polytouch"):
                warnings.add("Pedal, controllers and pitch bends remain in the original file; generation uses note events only.")
            elif msg.type == "sysex":
                warnings.add("SysEx remains in the original file and is not used for generation.")
        if any(active.values()):
            raise MidiInputError("The MIDI contains notes without note-offs. Re-export it with complete note endings.")
        song_end = max(song_end, tick)
        for channel, channel_notes in sorted(notes.items()):
            if channel == 9:
                warnings.add("Drum channels are excluded from chord-track selection.")
                continue
            if len(used_programs[channel]) > 1:
                raise MidiInputError("A musical part changes instrument inside the clip. Export a part with one instrument.")
            channel_notes.sort(key=lambda n: (n.onset, n.pitch, n.duration))
            onsets = defaultdict(int)
            for note in channel_notes:
                onsets[note.onset] += 1
            poly = max(onsets.values(), default=0)
            part_name = name if len(notes) == 1 else f"{name} · channel {channel + 1}"
            result.append(SourceTrack(len(result), part_name, next(iter(used_programs[channel]), 0),
                                      channel, tuple(channel_notes), poly * 100000 + len(channel_notes), track_index))

    if not result:
        raise MidiInputError("No melodic note tracks were found. Choose a MIDI chord progression.")
    # The default MIDI tempo applies until the first explicit event. A tempo
    # introduced later must not be silently applied to the beginning of a clip.
    events = sorted(set(tempo_events))
    initial_tempo = events[0][1] if events and events[0][0] == 0 else 500000
    if any(tempo != initial_tempo for _, tempo in events):
        raise MidiInputError("This prototype requires a constant tempo. Export a clip without tempo changes.")
    bar_ticks = midi.ticks_per_beat * 4
    if song_end not in (bar_ticks * 4, bar_ticks * 8):
        raise MidiInputError("The MIDI must span exactly four or eight complete bars, including its ending. Export that range from the DAW.")
    return MidiAsset(uuid.uuid4().hex, Path(filename).name or "Chords.mid",
                     hashlib.sha256(data).hexdigest(), data, midi.ticks_per_beat,
                     initial_tempo, song_end // bar_ticks, tuple(result), tuple(sorted(warnings)))


def generation_payload(asset: MidiAsset, track_id: int, instrument: int,
                       temperature: float, max_notes: int, silence: int,
                       request_id: str, seed: int = -1, melody: str = "single") -> dict:
    if melody not in ("single", "light", "poly"):
        raise MidiInputError("Choose Single-line, Light polyphony or Fuller polyphony.")
    if track_id not in range(len(asset.tracks)):
        raise MidiInputError("Select a chord track from the imported MIDI.")
    if instrument not in INSTRUMENTS:
        raise MidiInputError("Choose an available Instrumental Influence.")
    if not math.isfinite(temperature) or not .6 <= temperature <= 1.4:
        raise MidiInputError("Temperature must be between 0.6 and 1.4.")
    if isinstance(max_notes, bool) or not 1 <= max_notes <= 32:
        raise MidiInputError("Max notes per bar must be between 1 and 32.")
    if isinstance(silence, bool) or not 0 <= silence <= 9:
        raise MidiInputError("Silence must be between 0 and 9.")
    source = asset.tracks[track_id]
    bar_ticks = asset.ppq * 4
    bars = [{"notes": [], "ts_numerator": 4, "ts_denominator": 4, "future": False}
            for _ in range(asset.bars)]
    for note in source.notes:
        index = note.onset // bar_ticks
        if index >= asset.bars:
            raise MidiInputError("A source note begins after the end of the clip.")
        bars[index]["notes"].append({"pitch": note.pitch, "velocity": note.velocity,
                                    "onset_ticks": note.onset % bar_ticks,
                                    "duration_ticks": note.duration, "delta": 0})
    melody_bars = [{"notes": [], "ts_numerator": 4, "ts_denominator": 4, "future": False}
                   for _ in range(asset.bars)]
    target = {"id": 1, "bars": list(range(asset.bars)), "autoregressive": True,
              "attributes": {"silence_proportion": silence}}
    # The pinned expressive model uses levels 0, 1 and 2 for one, two
    # and three voices. These are learned bar-conditioning levels, not
    # strict limits on the actual number of sustained sounding notes.
    target["bar_attributes"] = {
        bar: {"bar_min_polyphony": 0, "bar_max_polyphony": {"single": 0, "light": 1, "poly": 2}[melody]}
        for bar in range(asset.bars)
    }
    return {
        "request_id": request_id, "model": "expressive_medium", "stream": False,
        "score": {"resolution": asset.ppq, "tempo": asset.tempo, "tracks": [
            {"instrument": source.program, "track_type": "melodic", "bars": bars},
            {"instrument": instrument, "track_type": "melodic", "bars": melody_bars},
        ]},
        "request": {
            "tracks": [
                {"id": 0, "bars": [], "ignore": False, "autoregressive": False},
                target,
            ],
            "controls": {"velocity": True, "microtiming": True},
            "config": {"model_dim": asset.bars, "bars_per_step": asset.bars,
                       "tracks_per_step": 1, "mask_mode": "attention", "seed": seed,
                       "temperature": temperature, "max_attempts": 3,
                       "novelty_check": False, "silence_check": True,
                       "polyphony_hard_limit": 1 if melody == "single" else 0, "density_hard_limit": max_notes,
                       "context": "all", "context_keep": [0], "num_candidates": 1},
        },
    }


def melody_bytes(asset: MidiAsset, score: dict, instrument: int,
                 max_notes: int | float, *, track_name: str = "Generated melody",
                 lift_velocity: bool = False, single_line: bool = False) -> tuple[bytes, dict]:
    """Export only the generated track, preserving source origin, tempo and meter."""
    try:
        ppq = int(score["resolution"])
        tracks = score["tracks"]
        target = tracks[1]
        bars = target["bars"]
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise MidiInputError("The engine returned an incomplete melody score.") from exc
    if ppq <= 0 or ppq > 32767 or len(tracks) != 2 or len(bars) != asset.bars:
        raise MidiInputError("The engine returned an unexpected track count, length or resolution.")
    if target.get("track_type", "melodic") != "melodic":
        raise MidiInputError("The generated part is not a melodic track.")
    midi = mido.MidiFile(type=1, ticks_per_beat=ppq)
    conductor = mido.MidiTrack()
    length = asset.bars * 4 * ppq
    conductor.extend([
        mido.MetaMessage("track_name", name="Tempo & meter"),
        mido.MetaMessage("set_tempo", tempo=asset.tempo),
        mido.MetaMessage("time_signature", numerator=4, denominator=4),
        mido.MetaMessage("end_of_track", time=length),
    ])
    melody = mido.MidiTrack()
    melody.append(mido.MetaMessage("track_name", name=track_name))
    melody.append(mido.Message("program_change", program=instrument, channel=0, time=0))
    rendered_notes = []
    note_count = 0
    trimmed = 0
    for index, bar in enumerate(bars):
        if (bar.get("ts_numerator", 4), bar.get("ts_denominator", 4)) != (4, 4):
            raise MidiInputError("The engine changed the requested 4/4 meter.")
        bar_notes = bar.get("notes", [])
        if len(bar_notes) > max_notes:
            raise MidiInputError("The engine exceeded Max notes per bar. This take was not accepted.")
        for note in bar_notes:
            try:
                pitch, velocity = int(note["pitch"]), int(note["velocity"])
                onset, duration = int(note["onset_ticks"]), int(note["duration_ticks"])
            except (KeyError, TypeError, ValueError) as exc:
                raise MidiInputError("The generated melody contains invalid notes.") from exc
            if not (0 <= pitch <= 127 and 1 <= velocity <= 127 and 0 <= onset < ppq * 4 and duration > 0):
                raise MidiInputError("The generated melody contains an invalid pitch, velocity or timing.")
            start = index * 4 * ppq + onset
            end = min(start + duration, length)
            if start + duration > length:
                trimmed += 1
            if lift_velocity and velocity < 64:
                velocity = 54 + round((velocity - 1) * 10 / 63)
            rendered_notes.append([start, end, pitch, velocity])
            note_count += 1
    if not note_count:
        raise MidiInputError("No melody notes were generated. Try another take or reduce Silence.")
    # A MIDI 1.0 note-off has no voice identity. Overlapping repetitions of
    # the same pitch can otherwise release the wrong note in a DAW. Preserve
    # every onset, ending the previous same-pitch note at the next onset.
    rendered_notes.sort(key=lambda n: (n[0], n[2], n[1]))
    last_by_pitch = {}
    repairs = 0
    for note in rendered_notes:
        prior = last_by_pitch.get(note[2])
        if prior is not None and prior[1] > note[0]:
            if prior[0] == note[0]:
                raise MidiInputError("The engine generated duplicate simultaneous notes. Try another take.")
            prior[1] = note[0]
            repairs += 1
        last_by_pitch[note[2]] = note

    single_line_repairs = 0
    if single_line:
        allowance = ppq // 2
        previous_long_note = None
        for note in rendered_notes:
            start, end, _, _ = note
            # A short note can overlap a held note for at most the allowance.
            if end - start <= allowance:
                continue
            if previous_long_note is not None and previous_long_note[1] - start > allowance:
                if previous_long_note[0] == start:
                    # At a shared onset, keep the lower pitch as a brief note.
                    if not allowance:
                        raise MidiInputError("The MIDI resolution cannot preserve a brief simultaneous note.")
                    previous_long_note[1] = start + allowance
                else:
                    previous_long_note[1] = start
                single_line_repairs += 1
            previous_long_note = note

    events = []
    for start, end, pitch, velocity in rendered_notes:
        events.extend([(start, 1, pitch, velocity), (end, 0, pitch, 0)])
    previous = 0
    for tick, is_on, pitch, velocity in sorted(events):
        melody.append(mido.Message("note_on" if is_on else "note_off", channel=0,
                                   note=pitch, velocity=velocity, time=tick - previous))
        previous = tick
    melody.append(mido.MetaMessage("end_of_track", time=max(0, length - previous)))
    midi.tracks.extend([conductor, melody])
    output = io.BytesIO()
    midi.save(file=output)
    stats = {"note_count": note_count, "trimmed_notes": trimmed, "overlap_repairs": repairs,
             "resolution": ppq, "bars": asset.bars}
    if single_line:
        stats["single_line_overlap_repairs"] = single_line_repairs
    return output.getvalue(), stats


def audition_bytes(asset: MidiAsset, track_id: int, melody: bytes | None = None,
                    *, original_instrument: int | None = None,
                    takes_instrument: int | None = None) -> bytes:
    """Temporary audition only: selected original chords, plus an optional take.

    Preserve the selected source channel's events and use separate channels for
    chords and melody so program changes, pedals and note-offs cannot collide.
    Original bytes and melody export bytes are never rewritten.
    """
    if track_id not in range(len(asset.tracks)):
        raise MidiInputError("Select a chord track for playback.")
    for program in (original_instrument, takes_instrument):
        if program is not None and (isinstance(program, bool) or not isinstance(program, int) or not 0 <= program <= 127):
            raise MidiInputError("Choose a valid playback instrument.")
    source = asset.tracks[track_id]
    original = mido.MidiFile(file=io.BytesIO(asset.original))
    take = mido.MidiFile(file=io.BytesIO(melody)) if melody is not None else None
    ppq = math.lcm(asset.ppq, take.ticks_per_beat) if take else asset.ppq
    if ppq > 32767:
        raise MidiInputError("These MIDI timing resolutions cannot be combined for audition. Melody export is still available.")
    output = mido.MidiFile(type=1, ticks_per_beat=ppq)
    length = asset.bars * 4 * ppq
    output.tracks.append(mido.MidiTrack([
        mido.MetaMessage("set_tempo", tempo=asset.tempo),
        mido.MetaMessage("time_signature", numerator=4, denominator=4),
        mido.MetaMessage("end_of_track", time=length),
    ]))

    def copy_channel(track, channel, destination, source_ppq, program):
        result = mido.MidiTrack()
        if program is not None:
            # Audition overrides select the GM bank explicitly, including for
            # MIDI files with no program message. Stored MIDI stays unchanged.
            result.extend([
                mido.Message("control_change", channel=destination, control=0, value=0),
                mido.Message("control_change", channel=destination, control=32, value=0),
                mido.Message("program_change", channel=destination, program=program),
            ])
        absolute = previous = 0
        for message in track:
            absolute += message.time
            if message.is_meta or not hasattr(message, "channel") or message.channel != channel:
                continue
            if program is not None and (message.type == "program_change" or
                    (message.type == "control_change" and message.control in (0, 32))):
                continue
            tick = absolute * ppq // source_ppq
            result.append(message.copy(channel=destination, time=tick - previous))
            previous = tick
        # Release sustained voices at the end without changing stored music.
        end = max(length, previous)
        result.append(mido.Message("control_change", channel=destination, control=64, value=0, time=end - previous))
        result.append(mido.Message("control_change", channel=destination, control=123, value=0))
        result.append(mido.MetaMessage("end_of_track"))
        return result

    output.tracks.append(copy_channel(original.tracks[source.midi_track_index], source.channel, 0,
                                      asset.ppq, original_instrument))
    if take is not None:
        output.tracks.append(copy_channel(take.tracks[1], 0, 1, take.ticks_per_beat, takes_instrument))
    stream = io.BytesIO()
    output.save(file=stream)
    return stream.getvalue()


def reference_melody(data: bytes, bars: int, instrument: int) -> tuple[int, dict]:
    """Use the accepted, exported take (including note-ending repairs) for remix."""
    midi = mido.MidiFile(file=io.BytesIO(data))
    parsed = parse_midi(data, "Reference.mid")
    result = {"instrument": instrument, "track_type": "melodic", "bars": [
        {"notes": [], "ts_numerator": 4, "ts_denominator": 4, "future": False}
        for _ in range(bars)]}
    for note in parsed.tracks[0].notes:
        bar, onset = divmod(note.onset, midi.ticks_per_beat * 4)
        result["bars"][bar]["notes"].append({"pitch": note.pitch, "velocity": note.velocity,
            "onset_ticks": onset, "duration_ticks": note.duration, "delta": 0})
    return midi.ticks_per_beat, result


def preserve_remix_reference(score: dict, reference: bytes, bars: int,
                             instrument: int, mode: str) -> dict:
    """Keep source rhythm/expression despite upstream delta/velocity resampling.

    Remix can resample microtiming even in Pitch mode. Use its chosen pitches
    (and Full durations), with the accepted source's onset schedule and velocity.
    """
    ppq, source = reference_melody(reference, bars, instrument)
    result = copy.deepcopy(score)
    try:
        old_ppq = int(result["resolution"])
        target = result["tracks"][1]
        if old_ppq <= 0 or len(target["bars"]) != bars:
            raise ValueError()
        for old_bar, new_bar in zip(source["bars"], target["bars"]):
            old_notes = sorted(old_bar["notes"], key=lambda n: (n["onset_ticks"], n["pitch"]))
            new_notes = sorted(new_bar["notes"], key=lambda n: (n["onset_ticks"], n["pitch"]))
            if len(old_notes) != len(new_notes):
                raise ValueError()
            for original, new in zip(old_notes, new_notes):
                new["onset_ticks"] = original["onset_ticks"]
                new["velocity"] = original["velocity"]
                new["delta"] = 0
                new["duration_ticks"] = (original["duration_ticks"] if mode == "pitch"
                    else round(int(new["duration_ticks"]) * ppq / old_ppq))
        result["resolution"] = ppq
        return result
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise MidiInputError("The remix did not retain the reference note schedule. No partial take was accepted.") from exc


def safe_stem(filename: str) -> str:
    value = re.sub(r"[^\w .-]", "_", Path(filename).stem).strip(" .")
    return (value or "Melody")[:70]

