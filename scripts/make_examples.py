"""Create original synthetic four/eight-bar chord fixtures for the prototype."""
from pathlib import Path

import mido


def chord_example(bars=4):
    midi = mido.MidiFile(type=1, ticks_per_beat=480)
    conductor = mido.MidiTrack([
        mido.MetaMessage("track_name", name="Tempo & meter"),
        mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(72)),
        mido.MetaMessage("time_signature", numerator=4, denominator=4),
        mido.MetaMessage("end_of_track", time=bars * 1920),
    ])
    chords = [(50, 57, 60, 65), (46, 53, 57, 62), (53, 60, 64, 69), (48, 55, 62, 64)]
    track = mido.MidiTrack([
        mido.MetaMessage("track_name", name="Piano chords"),
        mido.Message("program_change", program=0, channel=0),
    ])
    for index in range(bars):
        chord = chords[index % len(chords)]
        for pitch in chord:
            track.append(mido.Message("note_on", note=pitch, velocity=65 + index % 4, channel=0))
        for n, pitch in enumerate(chord):
            track.append(mido.Message("note_off", note=pitch, velocity=0, channel=0,
                                      time=1920 if n == 0 else 0))
    track.append(mido.MetaMessage("end_of_track"))
    midi.tracks.extend([conductor, track])
    return midi


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "Examples"
    root.mkdir(exist_ok=True)
    for bars in (4, 8):
        chord_example(bars).save(root / f"Evening_Chords_{bars}_Bars.mid")
