import AppKit
import Foundation
import SwiftUI
import UniformTypeIdentifiers

@MainActor
final class ModelSetup: ObservableObject {
    enum Phase { case checking, required, downloading, available }

    @Published private(set) var phase: Phase = .checking
    @Published private(set) var message: String?
    @Published private(set) var needsToken = false
    @Published private(set) var fraction: Double?
    @Published private(set) var verifying = false

    var onReady: ((URL) -> Void)?
    private var process: Process?
    private let selectedPathKey = "expressiveModelFile"

    func check() {
        run("check", path: UserDefaults.standard.string(forKey: selectedPathKey))
    }

    func locate() {
        let panel = NSOpenPanel()
        panel.title = "Locate Existing Model"
        panel.message = "Choose the expressive_medium-final.safetensors checkpoint."
        if let safetensors = UTType(filenameExtension: "safetensors") {
            panel.allowedContentTypes = [safetensors]
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        run("file", path: url.path)
    }

    func download(token: String) {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.utf8.count < 512 else {
            message = "Enter a Hugging Face read token."
            return
        }
        run("download", token: trimmed)
    }

    func cancelDownload() {
        stop()
        phase = .required
        message = "Download cancelled. Choose Download Model to retry."
    }

    func stop() {
        let previous = process
        process = nil
        if let previous, previous.isRunning { previous.terminate() }
    }

    private func run(_ mode: String, path: String? = nil, token: String = "") {
        guard process == nil else { return }
        guard let executable = Bundle.main.resourceURL?.appendingPathComponent("Worker/midigpt-worker"),
              FileManager.default.isExecutableFile(atPath: executable.path) else {
            phase = .required
            message = "The Python worker is missing. Reinstall MIDI GPT for macOS."
            return
        }
        phase = mode == "download" ? .downloading : .checking
        message = nil
        fraction = nil
        verifying = false

        let input = Pipe(), output = Pipe()
        let child = Process()
        child.executableURL = executable
        var arguments = ["--model-setup", mode, "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)"]
        if let path { arguments += ["--model", path] }
        child.arguments = arguments
        let inherited = ProcessInfo.processInfo.environment
        var environment = ["PATH": "/usr/bin:/bin", "HOME": NSHomeDirectory(), "LANG": "en_US.UTF-8",
                           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
                           "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                           "HF_HUB_OFFLINE": mode == "download" ? inherited["HF_HUB_OFFLINE"] ?? "0" : "1"]
        for key in ["HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "XDG_CACHE_HOME"] {
            environment[key] = inherited[key]
        }
        if mode == "download" {
            for key in ["HF_TOKEN", "HF_TOKEN_PATH", "HUGGING_FACE_HUB_TOKEN"] {
                environment[key] = inherited[key]
            }
        }
        child.environment = environment
        child.standardInput = input
        child.standardOutput = output
        child.standardError = FileHandle.nullDevice
        do {
            try child.run()
        } catch {
            phase = .required
            message = "Model setup could not start. Try again."
            return
        }
        process = child
        try? input.fileHandleForWriting.write(contentsOf: Data(token.utf8))
        try? input.fileHandleForWriting.close()

        let reader = output.fileHandleForReading
        Task.detached { [weak self] in
            var pending = Data()
            while true {
                let chunk = reader.availableData
                guard !chunk.isEmpty else { break }
                pending.append(chunk)
                while let end = pending.firstIndex(of: 10) {
                    let line = pending.prefix(upTo: end)
                    pending.removeSubrange(...end)
                    if let event = try? JSONDecoder().decode(SetupEvent.self, from: line) {
                        await self?.receive(event, from: child, rememberPath: mode == "file")
                    }
                }
            }
            await self?.handleEnd(of: child)
        }
    }

    private func receive(_ event: SetupEvent, from child: Process, rememberPath: Bool) {
        guard process === child else { return }
        switch event.event {
        case "download_progress":
            if let value = event.fraction { fraction = max(fraction ?? 0, value) }
        case "model_verifying":
            verifying = true
        case "model_ready":
            guard let path = event.path else { return }
            process = nil
            phase = .available
            needsToken = false
            if rememberPath { UserDefaults.standard.set(path, forKey: selectedPathKey) }
            onReady?(URL(fileURLWithPath: path))
        case "model_missing", "model_access", "setup_error":
            process = nil
            phase = .required
            if event.event == "model_access" { needsToken = true }
            message = event.message
        default:
            break
        }
    }

    private func handleEnd(of child: Process) {
        guard process === child else { return }
        process = nil
        phase = .required
        message = "Model setup stopped before it finished. Try again."
    }
}

private struct SetupEvent: Decodable, Sendable {
    let event: String
    let path: String?
    let message: String?
    let fraction: Double?
}
