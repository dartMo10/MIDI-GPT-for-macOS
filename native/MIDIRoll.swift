import AudioToolbox
import Foundation

/// One note for on-screen rendering only. Times are in quarter-note beats.
/// Display data is read from a copy of the MIDI bytes; files are never modified.
struct RollNote: Hashable, Decodable {
    let start: Double
    let length: Double
    let pitch: Int
}

enum MIDIRoll {
    /// Reads note events from Standard MIDI File data using Apple's AudioToolbox.
    /// Returns an empty list if the data cannot be read; rendering is non-essential.
    static func notes(from data: Data) -> [RollNote] {
        guard !data.isEmpty else { return [] }
        var sequence: MusicSequence?
        guard NewMusicSequence(&sequence) == noErr, let sequence else { return [] }
        defer { DisposeMusicSequence(sequence) }
        guard MusicSequenceFileLoadData(sequence, data as CFData, .midiType, MusicSequenceLoadFlags()) == noErr else {
            return []
        }
        var trackCount: UInt32 = 0
        MusicSequenceGetTrackCount(sequence, &trackCount)
        var result: [RollNote] = []
        for index in 0..<trackCount {
            var track: MusicTrack?
            guard MusicSequenceGetIndTrack(sequence, index, &track) == noErr, let track else { continue }
            var iterator: MusicEventIterator?
            guard NewMusicEventIterator(track, &iterator) == noErr, let iterator else { continue }
            defer { DisposeMusicEventIterator(iterator) }
            var hasEvent: DarwinBoolean = false
            MusicEventIteratorHasCurrentEvent(iterator, &hasEvent)
            while hasEvent.boolValue {
                var time: MusicTimeStamp = 0
                var type: MusicEventType = 0
                var pointer: UnsafeRawPointer?
                var size: UInt32 = 0
                MusicEventIteratorGetEventInfo(iterator, &time, &type, &pointer, &size)
                if type == kMusicEventType_MIDINoteMessage, let pointer {
                    let message = pointer.assumingMemoryBound(to: MIDINoteMessage.self).pointee
                    result.append(RollNote(start: time, length: Double(message.duration), pitch: Int(message.note)))
                }
                MusicEventIteratorNextEvent(iterator)
                MusicEventIteratorHasCurrentEvent(iterator, &hasEvent)
            }
        }
        return result.sorted { $0.start < $1.start }
    }

    static func notes(at url: URL) -> [RollNote] {
        notes(from: (try? Data(contentsOf: url)) ?? Data())
    }
}
