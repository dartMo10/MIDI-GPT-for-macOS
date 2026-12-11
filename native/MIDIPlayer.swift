import AVFoundation
import Foundation

/// A single Apple MIDI player, isolated from the interface while loading samples.
/// IDs keep a late load/stop from interrupting a newer audition.
actor MIDIAudition {
    private var player: AVMIDIPlayer?
    private var activeID: UUID?

    func play(url: URL, soundBank: URL, id: UUID) throws {
        player?.stop()
        player = nil
        activeID = nil
        let next = try AVMIDIPlayer(contentsOf: url, soundBankURL: soundBank)
        next.prepareToPlay()
        next.currentPosition = 0
        player = next
        activeID = id
        next.play(nil)
    }

    func position(id: UUID, clipDuration: Double) -> (fraction: Double, playing: Bool) {
        guard activeID == id, let player else { return (0, false) }
        return (min(1, max(0, player.currentPosition / max(0.001, clipDuration))), player.isPlaying)
    }

    func stop(id: UUID) {
        guard activeID == id else { return }
        player?.stop()
        player = nil
        activeID = nil
    }
}
