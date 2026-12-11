import AppKit
import Foundation
import SwiftUI
import UniformTypeIdentifiers

enum CreateMode: String, CaseIterable, Decodable {
    case melody, chords

    var title: String { rawValue.capitalized }
    var opposite: Self { self == .melody ? .chords : .melody }
}

struct ChordTrack: Decodable, Identifiable {
    let id: Int
    let name: String
    let program: Int
    let channel: Int
    let noteCount: Int
    let notes: [RollNote]
    enum CodingKeys: String, CodingKey {
        case id, name, program, channel, notes
        case noteCount = "note_count"
    }
}

struct ImportedMIDI: Decodable, Identifiable {
    let id: String
    let filename: String
    let sha256: String
    let bars: Int
    let tempoBPM: Double
    let tracks: [ChordTrack]
    let selectedTrack: Int
    let warnings: [String]
    let detectedType: CreateMode
    let detectedKeys: [Int: String]
    let melodyTrack: Int
    enum CodingKeys: String, CodingKey {
        case id, filename, sha256, bars, tracks, warnings
        case tempoBPM = "tempo_bpm"
        case selectedTrack = "selected_track"
        case detectedType = "detected_type"
        case detectedKeys = "detected_keys"
        case melodyTrack = "melody_track"
    }
}

struct TakeStats: Decodable {
    let noteCount: Int
    let trimmedNotes: Int
    let overlapRepairs: Int
    let singleLineOverlapRepairs: Int?
    let bars: Int
    enum CodingKeys: String, CodingKey {
        case bars
        case noteCount = "note_count"
        case trimmedNotes = "trimmed_notes"
        case overlapRepairs = "overlap_repairs"
        case singleLineOverlapRepairs = "single_line_overlap_repairs"
    }
}

struct MIDITake: Decodable, Identifiable {
    let id: String
    let filePath: String
    let filename: String
    let seed: Int?
    let stats: TakeStats
    let name: String
    let sourceName: String?
    let settings: TakeSettings
    let creation: CreateMode
    let chordNames: [String]?
    var influence = ""
    var temperature = 1.0
    var notes: [RollNote] = []
    var exportName: String { "Take \(name)_\(creation.title).mid" }
    var sourceDescription: String { sourceName.map { "from Take \($0)" } ?? "Reference \(creation.opposite.rawValue)" }
    var fileURL: URL { URL(fileURLWithPath: filePath) }
    enum CodingKeys: String, CodingKey {
        case id, filename, seed, stats, name, settings, creation
        case filePath = "file_path"
        case sourceName = "source_name"
        case chordNames = "chord_names"
    }
}

struct TakeSettings: Decodable {
    let instrument: Int
    let temperature: Double
    let trackID: Int
    let style: String?
    let chordsPerBar: Int?
    enum CodingKeys: String, CodingKey {
        case instrument, temperature, style
        case trackID = "track_id"
        case chordsPerBar = "chords_per_bar"
    }
}

struct PrototypeError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

enum ReferenceChange {
    case toolbar(CreateMode)
    case droppedMIDI(ImportedMIDI, sourcePath: String)
    case promote(MIDITake)

    private var mode: CreateMode {
        switch self {
        case .toolbar(let mode): return mode
        case .droppedMIDI(let imported, _): return imported.detectedType.opposite
        case .promote(let take): return take.creation.opposite
        }
    }

    var title: String {
        if case .promote(let take) = self { return "Use Take \(take.name) as Reference?" }
        return "Switch to \(mode.title) mode?"
    }

    var message: String {
        let warning = "The current Reference MIDI and all takes will be cleared."
        if case .toolbar = self { return warning }
        return "Switching to \(mode.title) mode. \(warning)"
    }

    var action: String {
        if case .toolbar = self { return "Switch" }
        return "Replace"
    }
}

@MainActor
final class AppModel: ObservableObject {
    static let shared = AppModel()
    static let instruments: [(Int, String)] = [(0, "Acoustic piano"), (42, "Cello"), (73, "Flute"), (11, "Vibraphone")]
    static let polyphonyLabels = ["Single-line", "Light polyphony", "Fuller polyphony"]
    static let majorKeys = ["C", "D♭", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"].map { "\($0) major" }
    static let minorKeys = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "G♯", "A", "B♭", "B"].map { "\($0) minor" }

    @Published var asset: ImportedMIDI?
    @Published private(set) var creation: CreateMode = .melody
    @Published var chordInfluence = 0
    @Published var chordTemperature = 1.0
    @Published var chordKey = "auto"
    @Published var chordsPerBar = 1
    @Published var ending = "resolve"
    @Published var complexity = "simple"
    @Published var chordStyle = "sustained"
    @Published var voicing = 3.0
    @Published var varyChords = false
    @Published var sourceNotes: [RollNote] = []
    @Published var selectedTrack = 0 {
        didSet {
            if oldValue != selectedTrack {
                stopPlayback()
                sourceNotes = asset?.tracks.first { $0.id == selectedTrack }?.notes ?? []
            }
        }
    }
    @Published var influence = 0
    // Polyphony starts at 0 and remains independent of Instrumental Influence.
    @Published var melodyMode = "single"
    var polyphonyLevel: Double {
        get { melodyMode == "poly" ? 2 : melodyMode == "light" ? 1 : 0 }
        set {
            switch newValue.rounded() {
            case 1: melodyMode = "light"
            case 2: melodyMode = "poly"
            default: melodyMode = "single"
            }
        }
    }
    @Published var temperature = 1.0
    @Published var generationCount = 2.0
    @Published var iterationStrategy = "chain"
    @Published var remixAmount = 0.1
    @Published var remixMode = "pitch"
    @Published var maxNotes = 8.0
    @Published var silence = 3.0
    @Published var originalPlaybackInstrument = 0 {
        didSet { UserDefaults.standard.set(originalPlaybackInstrument, forKey: "originalPlaybackInstrument"); stopPlayback() }
    }
    @Published var takesPlaybackInstrument = 0 {
        didSet { UserDefaults.standard.set(takesPlaybackInstrument, forKey: "takesPlaybackInstrument"); stopPlayback() }
    }
    @Published var seedMode = "random" {
        didSet { UserDefaults.standard.set(seedMode, forKey: "seedMode") }
    }
    @Published var fixedSeedText = "0" {
        didSet {
            if let value = fixedSeed { UserDefaults.standard.set(value, forKey: "fixedSeed") }
        }
    }
    @Published var takes: [MIDITake] = []
    @Published var selectedTakeID: String?
    @Published var engineReady = false
    @Published var engineStarting = false
    @Published var importing = false
    @Published var pendingReferenceChange: ReferenceChange?
    @Published var generating = false
    @Published var cancelling = false
    @Published var progress = "Starting the local music engine…"
    @Published var errorMessage: String?
    @Published var generationIndex = 0
    @Published var generationTotal = 0
    @Published var playingRowID: String?
    @Published var preparingRowID: String?
    @Published var playbackFraction = 0.0

    let modelSetup = ModelSetup()
    private var worker: Process?
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var outputBuffer = Data()
    private var recentErrors = ""
    private var token = ""
    private var port: Int?
    private var currentRequestID: String?
    private var stopping = false
    private var generationTask: Task<Void, Never>?
    private var startupTask: Task<Void, Never>?
    private var sessionRoot: URL?
    private var protectedSourcePaths: Set<String> = []
    private var nextRound = 1
    private var inactiveMode: (takes: [MIDITake], selected: String?, track: Int, nextRound: Int)?
    private let audition = MIDIAudition()
    private var playbackTask: Task<Void, Never>?
    private var playbackID = UUID()

    private let http: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 650
        config.timeoutIntervalForResource = 660
        config.connectionProxyDictionary = [:]
        return URLSession(configuration: config)
    }()

    var busy: Bool { generating || importing || pendingReferenceChange != nil }
    private var hasTakes: Bool { !takes.isEmpty || inactiveMode?.takes.isEmpty == false }
    var selectedTake: MIDITake? { takes.first { $0.id == selectedTakeID } }
    var detectedKey: String? { asset?.detectedKeys[selectedTrack] }
    var influenceName: String { Self.instruments.first { $0.0 == influence }?.1 ?? "Acoustic piano" }
    var fixedSeed: Int? {
        guard let value = Int(fixedSeedText), (0...2_147_483_647).contains(value) else { return nil }
        return value
    }

    private init() {
        modelSetup.onReady = { [weak self] url in self?.startEngine(with: url) }
        let defaults = UserDefaults.standard
        if let number = defaults.object(forKey: "originalPlaybackInstrument") as? Int,
           Self.instruments.contains(where: { $0.0 == number }) { originalPlaybackInstrument = number }
        if let number = defaults.object(forKey: "takesPlaybackInstrument") as? Int,
           Self.instruments.contains(where: { $0.0 == number }) { takesPlaybackInstrument = number }
        if defaults.string(forKey: "seedMode") == "fixed" { seedMode = "fixed" }
        if let number = defaults.object(forKey: "fixedSeed") as? Int,
           (0...2_147_483_647).contains(number) { fixedSeedText = String(number) }
    }

    func start() {
        guard worker == nil else { return }
        errorMessage = nil
        modelSetup.check()
    }

    private func startEngine(with model: URL) {
        guard worker == nil else { return }
        errorMessage = nil
        engineStarting = true
        engineReady = false
        stopping = false
        outputBuffer.removeAll()
        recentErrors = ""
        port = nil
        token = UUID().uuidString + UUID().uuidString
        progress = "Loading the expressive music model…"
        do {
            guard let resources = Bundle.main.resourceURL else {
                throw PrototypeError(message: "The app resources are missing. Rebuild or reinstall the prototype.")
            }
            let executable = resources.appendingPathComponent("Worker/midigpt-worker")
            guard FileManager.default.isExecutableFile(atPath: executable.path),
                  FileManager.default.fileExists(atPath: model.path) else {
                throw PrototypeError(message: "The music engine or the selected model is missing. Restart the engine to check model setup again.")
            }
            let support = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                      appropriateFor: nil, create: true)
            let root = support.appendingPathComponent("MIDI-GPT Prototype/Sessions/\(UUID().uuidString)", isDirectory: true)
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
                                                     attributes: [.posixPermissions: 0o700])
            sessionRoot = root
            let process = Process()
            process.executableURL = executable
            process.arguments = ["--model", model.path, "--data-root", root.path,
                                 "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)"]
            process.currentDirectoryURL = root
            process.environment = [
                "PATH": "/usr/bin:/bin", "HOME": NSHomeDirectory(), "LANG": "en_US.UTF-8",
                "MIDIGPT_APP_TOKEN": token, "MIDIGPT_FAILED_REQUESTS_LOG": "/dev/null",
                "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
                "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "OMP_NUM_THREADS": "4", "TOKENIZERS_PARALLELISM": "false",
            ]
            let out = Pipe(), err = Pipe()
            stdoutPipe = out
            stderrPipe = err
            process.standardOutput = out
            process.standardError = err
            out.fileHandleForReading.readabilityHandler = { [weak self] handle in
                let data = handle.availableData
                if data.isEmpty { handle.readabilityHandler = nil; return }
                Task { @MainActor in self?.readOutput(data) }
            }
            err.fileHandleForReading.readabilityHandler = { [weak self] handle in
                let data = handle.availableData
                if data.isEmpty { handle.readabilityHandler = nil; return }
                Task { @MainActor in
                    guard let self else { return }
                    self.recentErrors = String((self.recentErrors + String(decoding: data, as: UTF8.self)).suffix(6000))
                }
            }
            process.terminationHandler = { [weak self] child in
                Task { @MainActor in
                    guard let self, !self.stopping,
                          self.worker?.processIdentifier == child.processIdentifier else { return }
                    self.worker = nil
                    self.engineReady = false
                    self.engineStarting = false
                    self.generating = false
                    self.cancelling = false
                    self.progress = "Music engine stopped"
                    self.errorMessage = self.errorMessage ?? "The local music engine stopped (code \(child.terminationStatus)). Completed takes and the original MIDI are retained. Restart the engine to continue."
                }
            }
            worker = process
            try process.run()
            startupTask = Task { [weak self] in
                try? await Task.sleep(for: .seconds(90))
                guard !Task.isCancelled, let self, !self.engineReady, self.engineStarting else { return }
                self.stop()
                self.errorMessage = "The music engine took too long to start. Restart the engine and try again."
                self.progress = "Engine startup timed out"
            }
        } catch {
            worker = nil
            engineStarting = false
            progress = "Music engine unavailable"
            errorMessage = error.localizedDescription
        }
    }

    private func readOutput(_ data: Data) {
        outputBuffer.append(data)
        while let end = outputBuffer.firstIndex(of: 10) {
            let line = outputBuffer.prefix(upTo: end)
            outputBuffer.removeSubrange(...end)
            guard let message = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] else { continue }
            if message["event"] as? String == "ready", let readyPort = message["port"] as? Int {
                port = readyPort
                Task { await confirmReady() }
            } else if message["event"] as? String == "error" {
                errorMessage = message["message"] as? String ?? "The music engine could not start."
            }
        }
    }

    private func confirmReady() async {
        for _ in 0..<30 {
            guard worker?.isRunning == true, !stopping else { return }
            do {
                _ = try await api("/health", method: "GET")
                engineReady = true
                engineStarting = false
                startupTask?.cancel()
                progress = asset == nil ? "Ready · import a MIDI Reference" : "Ready to generate"
                return
            } catch { try? await Task.sleep(for: .milliseconds(200)) }
        }
        errorMessage = "The music engine started but could not accept requests. Restart it to try again."
    }

    func stop() {
        stopPlayback()
        modelSetup.stop()
        stopping = true
        startupTask?.cancel()
        generationTask?.cancel()
        guard let process = worker else { return }
        worker = nil
        engineReady = false
        engineStarting = false
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        stderrPipe?.fileHandleForReading.readabilityHandler = nil
        if process.isRunning {
            process.terminate()
            DispatchQueue.global().asyncAfter(deadline: .now() + 2) {
                if process.isRunning { kill(process.processIdentifier, SIGKILL) }
            }
        }
    }

    func restart() {
        guard !busy else { return }
        stop()
        // Worker-held imported assets are per session; completed exported files
        // stay on disk, but a new source must be imported into the new worker.
        clearReference()
        start()
    }

    private func api(_ path: String, method: String = "POST", body: Data? = nil,
                     contentType: String = "application/json") async throws -> Data {
        guard let port, let url = URL(string: "http://127.0.0.1:\(port)\(path)") else {
            throw PrototypeError(message: "The music engine is not ready yet.")
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.httpBody = body
        request.setValue(token, forHTTPHeaderField: "X-MIDIGPT-Token")
        request.setValue(contentType, forHTTPHeaderField: "Content-Type")
        let (data, response) = try await http.data(for: request)
        guard let response = response as? HTTPURLResponse, (200..<300).contains(response.statusCode) else {
            let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            let detail = json?["detail"] as? String
            throw PrototypeError(message: detail ?? "The music engine could not complete the request. Check the MIDI input and try again.")
        }
        return data
    }

    private func json(_ object: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: object)
    }

    func openMIDI() {
        guard engineReady, !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "Import MIDI Reference"
        panel.message = "Choose four or eight complete 4/4 bars at a constant tempo."
        panel.allowedContentTypes = [.midi]
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            Task { await importMIDI(url) }
        }
    }

    func example(bars: Int) {
        guard engineReady, !busy, let resources = Bundle.main.resourceURL else { return }
        Task { await importMIDI(resources.appendingPathComponent("Examples/Evening_Chords_\(bars)_Bars.mid")) }
    }

    func importMIDI(_ url: URL, confirmDroppedModeSwitch: Bool = false) async {
        guard engineReady, !busy else { return }
        guard url.isFileURL else { errorMessage = "Choose a MIDI file stored on this Mac."; return }
        guard ["mid", "midi"].contains(url.pathExtension.lowercased()) else {
            errorMessage = "Choose a .mid or .midi file."; return
        }
        importing = true
        errorMessage = nil
        let previousProgress = progress
        progress = "Reading MIDI…"
        defer { importing = false }
        do {
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            let size = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            guard size <= 10 * 1024 * 1024 else { throw PrototypeError(message: "Choose a MIDI file smaller than 10 MB.") }
            let data = try Data(contentsOf: url)
            let filename = url.lastPathComponent.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed.subtracting(CharacterSet(charactersIn: "&+#=?"))) ?? "Chords.mid"
            let sourcePath = url.standardizedFileURL.resolvingSymlinksInPath().path
            let response = try await api("/app/import?filename=\(filename)", body: data, contentType: "audio/midi")
            let imported = try JSONDecoder().decode(ImportedMIDI.self, from: response)
            if confirmDroppedModeSwitch && imported.detectedType.opposite != creation && hasTakes {
                progress = previousProgress
                pendingReferenceChange = .droppedMIDI(imported, sourcePath: sourcePath)
            } else {
                useImportedReference(imported, sourcePath: sourcePath)
            }
        } catch {
            errorMessage = error.localizedDescription
            progress = asset == nil ? "Import another MIDI file" : "Previous MIDI remains selected"
        }
    }

    private func track(for mode: CreateMode, in asset: ImportedMIDI) -> Int {
        mode == .chords ? asset.melodyTrack : asset.selectedTrack
    }

    private func clearReference() {
        asset = nil
        selectedTrack = 0
        sourceNotes = []
        clearTakes()
    }

    private func clearTakes() {
        takes = []
        selectedTakeID = nil
        nextRound = 1
        inactiveMode = nil
    }

    private func useImportedReference(_ imported: ImportedMIDI, sourcePath: String) {
        replaceReference(with: imported)
        protectedSourcePaths.insert(sourcePath)
    }

    private func replaceReference(with imported: ImportedMIDI) {
        stopPlayback()
        asset = imported
        creation = imported.detectedType.opposite
        selectedTrack = track(for: creation, in: imported)
        sourceNotes = imported.tracks.first { $0.id == selectedTrack }?.notes ?? []
        clearTakes()
        progress = "Ready · Reference locked"
    }

    func requestToolbarSwitch(to mode: CreateMode) {
        guard !busy, creation != mode else { return }
        if hasTakes {
            pendingReferenceChange = .toolbar(mode)
        } else {
            changeCreation(to: mode)
        }
    }

    func requestPromotion(_ take: MIDITake) {
        guard engineReady, !busy, takes.contains(where: { $0.id == take.id }) else { return }
        pendingReferenceChange = .promote(take)
    }

    func confirmReferenceChange(_ change: ReferenceChange) {
        pendingReferenceChange = nil
        guard !busy else { return }
        switch change {
        case .toolbar(let mode):
            stopPlayback()
            clearReference()
            creation = mode
            errorMessage = nil
            if engineReady { progress = "Ready · import a MIDI Reference" }
        case .droppedMIDI(let imported, let sourcePath):
            guard engineReady else { return }
            useImportedReference(imported, sourcePath: sourcePath)
        case .promote(let take):
            Task { await promote(take) }
        }
    }

    func changeCreation(to mode: CreateMode) {
        guard !busy, creation != mode else { return }
        stopPlayback()
        creation = mode
        let previous = inactiveMode
        inactiveMode = (takes, selectedTakeID, selectedTrack, nextRound)
        takes = previous?.takes ?? []
        selectedTakeID = previous?.selected
        nextRound = previous?.nextRound ?? 1
        if let asset { selectedTrack = previous?.track ?? track(for: mode, in: asset) }
        errorMessage = nil
    }

    func promote(_ take: MIDITake) async {
        guard engineReady, !busy, let asset, takes.contains(where: { $0.id == take.id }) else { return }
        importing = true
        errorMessage = nil
        defer { importing = false }
        do {
            let response = try await api("/app/promote", body: json(["asset_id": asset.id, "take_id": take.id]))
            replaceReference(with: try JSONDecoder().decode(ImportedMIDI.self, from: response))
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func take(atDroppedURL url: URL) -> MIDITake? {
        let path = url.standardizedFileURL.path
        return takes.first { take in
            path == take.fileURL.standardizedFileURL.path || path == dragURL(for: take)?.standardizedFileURL.path
        }
    }

    func generate() {
        beginRound(from: nil)
    }

    func primaryAction() {
        if takes.isEmpty { generate() } else { iterate() }
    }

    func iterate() {
        guard let take = selectedTake else { return }
        beginRound(from: take)
    }

    private func beginRound(from startingTake: MIDITake?) {
        guard engineReady, !busy, let asset else { return }
        guard seedMode != "fixed" || fixedSeed != nil else {
            errorMessage = "Enter a seed number from 0 to 2147483647 in Preferences, or choose Random."
            return
        }
        if let startingTake { selectedTrack = startingTake.settings.trackID }
        stopPlayback()
        generating = true
        cancelling = false
        errorMessage = nil
        generationTotal = Int(generationCount)
        generationIndex = 0
        let round = startingTake == nil ? 1 : nextRound
        let strategy = iterationStrategy
        let output = creation
        var settings: [String: Any] = ["asset_id": asset.id, "track_id": selectedTrack,
                                      "instrument": influence, "temperature": temperature,
                                      "max_notes": Int(maxNotes), "silence": Int(silence),
                                      "round": round, "strategy": strategy,
                                      "amount": remixAmount, "mode": remixMode, "melody": melodyMode, "seed_mode": seedMode,
                                      "creation": output.rawValue, "batch_id": UUID().uuidString]
        if output == .chords {
            settings.merge(["instrument": chordInfluence, "temperature": chordTemperature, "key": chordKey,
                            "chords_per_bar": chordsPerBar, "ending": ending, "complexity": complexity,
                            "style": chordStyle, "voicing": Int(voicing),
                            "vary_chords": varyChords]) { _, value in value }
        }
        if seedMode == "fixed", let fixedSeed { settings["base_seed"] = fixedSeed }
        generationTask = Task { [weak self] in
            guard let self else { return }
            var failures: [String] = []
            var completed = 0
            var reference = startingTake
            defer {
                self.generating = false
                self.cancelling = false
                self.currentRequestID = nil
            }
            for index in 1...self.generationTotal {
                if self.cancelling || Task.isCancelled { break }
                self.generationIndex = index
                let name = "\(round)\(String(UnicodeScalar(64 + index)!))"
                self.progress = "\(reference == nil ? "Generating" : "Remixing") Take \(name)…"
                do {
                    settings["take_index"] = index
                    settings["source_take_id"] = reference?.id
                    let data = try await self.api("/app/prepare", body: self.json(settings))
                    guard let prepared = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                          let jobID = prepared["job_id"] as? String,
                          let payload = prepared["payload"] as? [String: Any] else {
                        throw PrototypeError(message: "The take could not be prepared.")
                    }
                    guard var take = try await self.finishTake(jobID: jobID, payload: payload) else { break }
                    guard let root = self.sessionRoot,
                          take.fileURL.standardizedFileURL.path.hasPrefix(root.standardizedFileURL.path + "/") else {
                        throw PrototypeError(message: "The generated file is outside this app session.")
                    }
                    // A new Generate replaces the visible round set only once
                    // its first take succeeds. A failed request retains prior work.
                    if startingTake == nil && completed == 0 { self.takes = [] }
                    self.nextRound = round + 1
                    take.influence = Self.instruments.first { $0.0 == take.settings.instrument }?.1 ?? "Acoustic piano"
                    take.temperature = take.settings.temperature
                    take.notes = MIDIRoll.notes(at: take.fileURL)
                    self.takes.append(take)
                    self.selectedTakeID = take.id
                    completed += 1
                    // Generate keeps every take independent of prior outputs.
                    // Only Chain iterations advance their remix reference.
                    if startingTake != nil && strategy == "chain" { reference = take }
                } catch {
                    if self.cancelling || Task.isCancelled { break }
                    failures.append("Take \(name): \(error.localizedDescription)")
                    // A failed link cannot silently become a fresh take or a
                    // variation of an unintended parent. Keep completed takes.
                    break
                }
                self.currentRequestID = nil
            }
            if self.cancelling || Task.isCancelled {
                self.progress = "Cancelled · completed takes retained"
            } else if failures.isEmpty {
                self.progress = "\(completed) \(completed == 1 ? "take" : "takes") ready"
            } else {
                self.progress = "\(completed) of \(self.generationTotal) takes completed"
                self.errorMessage = failures.joined(separator: "\n")
            }
        }
    }

    private func finishTake(jobID: String, payload: [String: Any]) async throws -> MIDITake? {
        var request = payload
        for _ in 0..<2 {
            if cancelling || Task.isCancelled { return nil }
            currentRequestID = request["request_id"] as? String
            let data = try await api("/generate", body: json(request))
            guard let result = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                throw PrototypeError(message: "The music engine returned an unreadable response.")
            }
            if cancelling || Task.isCancelled || result["status"] as? String == "cancelled" { return nil }
            let takeData = try await api("/app/finish", body: json(["job_id": jobID, "response": result]))
            if let envelope = try JSONSerialization.jsonObject(with: takeData) as? [String: Any],
               let retry = envelope["retry_payload"] as? [String: Any] {
                request = retry
            } else {
                return try JSONDecoder().decode(MIDITake.self, from: takeData)
            }
        }
        throw PrototypeError(message: "The chord take could not be completed after a retry.")
    }

    func stopPlayback() {
        let oldID = playbackID
        playbackID = UUID()
        playbackTask?.cancel()
        playbackTask = nil
        playingRowID = nil
        preparingRowID = nil
        playbackFraction = 0
        Task { await audition.stop(id: oldID) }
    }

    func play(_ take: MIDITake? = nil) {
        if let take { selectedTrack = take.settings.trackID; selectedTakeID = take.id }
        let row = take?.id ?? "original"
        if playingRowID == row || preparingRowID == row { stopPlayback(); return }
        stopPlayback()
        guard let asset else { return }
        let id = playbackID
        preparingRowID = row
        playbackTask = Task { [weak self] in
            guard let self else { return }
            do {
                guard let bank = Bundle.main.resourceURL?.appendingPathComponent("SoundFonts/FluidR3_GM.sf2"),
                      FileManager.default.fileExists(atPath: bank.path) else {
                    throw PrototypeError(message: "The audition sound bank is missing. Rebuild the complete app.")
                }
                var body: [String: Any] = ["asset_id": asset.id, "track_id": self.selectedTrack,
                    "original_instrument": self.originalPlaybackInstrument,
                    "takes_instrument": self.takesPlaybackInstrument]
                if let take { body["take_id"] = take.id }
                let data = try await self.api("/app/audition", body: self.json(body))
                guard !Task.isCancelled, self.playbackID == id else { return }
                guard let response = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let path = response["file_path"] as? String else {
                    throw PrototypeError(message: "The audition MIDI could not be prepared.")
                }
                try await self.audition.play(url: URL(fileURLWithPath: path), soundBank: bank, id: id)
                guard !Task.isCancelled, self.playbackID == id else { await self.audition.stop(id: id); return }
                self.preparingRowID = nil
                self.playingRowID = row
                let duration = response["duration"] as? Double ?? Double(asset.bars * 4) * 60 / asset.tempoBPM
                while !Task.isCancelled && self.playbackID == id {
                    let position = await self.audition.position(id: id, clipDuration: duration)
                    guard !Task.isCancelled, self.playbackID == id else { break }
                    self.playbackFraction = position.fraction
                    if !position.playing || position.fraction >= 1 { self.stopPlayback(); break }
                    try await Task.sleep(for: .milliseconds(33))
                }
            } catch {
                guard !Task.isCancelled, self.playbackID == id else { return }
                self.stopPlayback()
                self.errorMessage = "Playback unavailable: \(error.localizedDescription)"
            }
        }
    }

    func cancel() {
        guard generating, !cancelling else { return }
        cancelling = true
        progress = "Cancelling · completed takes will be retained…"
        Task { [weak self] in
            guard let self else { return }
            for _ in 0..<5 {
                guard self.generating else { return }
                if let requestID = self.currentRequestID {
                    if (try? await self.api("/generate/\(requestID)/cancel", body: Data("{}".utf8))) != nil { return }
                }
                try? await Task.sleep(for: .milliseconds(300))
            }
        }
    }

    func exportSelected() {
        guard let take = selectedTake else { return }
        exportTake(take)
    }

    func exportTake(_ take: MIDITake) {
        selectedTakeID = take.id
        let panel = NSSavePanel()
        panel.title = take.creation == .chords ? "Export chords MIDI" : "Export melody MIDI"
        panel.allowedContentTypes = [.midi]
        panel.nameFieldStringValue = take.exportName
        panel.canCreateDirectories = true
        guard panel.runModal() == .OK, let destination = panel.url else { return }
        guard !protectedSourcePaths.contains(destination.standardizedFileURL.resolvingSymlinksInPath().path) else {
            errorMessage = "Choose a different filename. Original imported MIDI files cannot be overwritten."
            return
        }
        do {
            // Save-panel overwrite confirmation occurs before this atomic write.
            try Data(contentsOf: take.fileURL).write(to: destination, options: .atomic)
            progress = "Exported \(destination.lastPathComponent) · \(take.creation.rawValue) only"
        } catch { errorMessage = "The MIDI could not be saved: \(error.localizedDescription)" }
    }

    private func dragURL(for take: MIDITake) -> URL? {
        sessionRoot?.appendingPathComponent("Drag/\(take.id)", isDirectory: true)
            .appendingPathComponent(take.exportName)
    }

    /// Finder and DAWs receive the named MIDI itself. The Reference drop
    /// target recognizes its URL inside the current app session.
    func dragFile(for take: MIDITake) -> URL {
        if let named = dragURL(for: take) {
            let folder = named.deletingLastPathComponent()
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try? FileManager.default.removeItem(at: named)
            if (try? FileManager.default.copyItem(at: take.fileURL, to: named)) != nil { return named }
        }
        return take.fileURL
    }

    func revealSelected() {
        guard let take = selectedTake else { return }
        revealTake(take)
    }

    func revealTake(_ take: MIDITake) {
        NSWorkspace.shared.activateFileViewerSelecting([take.fileURL])
    }
}
