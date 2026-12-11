import AppKit
import SwiftUI
import UniformTypeIdentifiers

private let appName = "MIDI GPT for macOS"

@MainActor
final class PrototypeDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) { AppModel.shared.stop() }
}

@main
struct MIDIGPTApp: App {
    @NSApplicationDelegateAdaptor(PrototypeDelegate.self) var delegate
    @StateObject private var model = AppModel.shared

    var body: some Scene {
        WindowGroup(appName) {
            ContentView(model: model)
                .frame(minWidth: 980, minHeight: 700)
                .task { model.start() }
                .onOpenURL { url in Task { await model.importMIDI(url) } }
        }
        .defaultSize(width: 1036, height: 800)
        .commands {
            CommandGroup(replacing: .appSettings) {
                SettingsLink { Text("Preferences…") }
                    .keyboardShortcut(",", modifiers: .command)
            }
            CommandGroup(replacing: .newItem) {
                Button("Import MIDI…") { model.openMIDI() }
                    .keyboardShortcut("o")
                    .disabled(!model.engineReady || model.busy)
                Menu("Open Example Chords") {
                    Button("Four Bars") { model.example(bars: 4) }
                    Button("Eight Bars") { model.example(bars: 8) }
                }.disabled(!model.engineReady || model.busy)
            }
            CommandGroup(after: .importExport) {
                Button("Generate or Iterate") { model.primaryAction() }
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(!model.engineReady || model.busy || model.asset == nil)
                Button("Export Selected Take…") { model.exportSelected() }
                    .keyboardShortcut("s", modifiers: [.command, .shift])
                    .disabled(model.selectedTake == nil)
            }
        }
        Settings {
            PreferencesView(model: model)
        }
    }
}

// MARK: - Palette (plan-of-record A5 light / A6 dark)

extension NSColor {
    convenience init(hex: UInt32, alpha: CGFloat = 1) {
        self.init(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
    }
}

extension Color {
    /// A color that follows the Mac's Light/Dark appearance automatically.
    static func adaptive(_ light: NSColor, _ dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
        })
    }
    static func adaptive(_ light: UInt32, _ dark: UInt32) -> Color {
        adaptive(NSColor(hex: light), NSColor(hex: dark))
    }
}

enum Theme {
    static let window = Color.adaptive(0xF7F1E9, 0x0A1120)
    static let text = Color.adaptive(0x2B2520, 0xF1EBE2)
    static let secondary = Color.adaptive(0x62564B, 0xB9AE9F)
    static let sectionLabel = Color.adaptive(0x5A4232, 0xF1EBE2)
    static let accent = Color.adaptive(0x2D6CB5, 0x5B9BE6)
    static let generate = Color.adaptive(0x2964AA, 0x2F6FC0)
    static let headingTile = Color.adaptive(0x2D6CB5, 0x2F6FC0)
    static let divider = Color.adaptive(NSColor(hex: 0x785A3C, alpha: 0.18), NSColor(hex: 0xE2C49A, alpha: 0.22))
    static let grid = Color.adaptive(NSColor(hex: 0x5A4232, alpha: 0.11), NSColor(hex: 0xC8DCFF, alpha: 0.08))
    static let glassEdge = Color.adaptive(NSColor(hex: 0x6E4E2E, alpha: 0.55), NSColor(hex: 0xE2C49A, alpha: 0.32))
    static let glassFallback = Color.adaptive(NSColor(white: 1, alpha: 0.55), NSColor(hex: 0x0E182C, alpha: 0.62))
    static let rowRule = Color.adaptive(NSColor(hex: 0xE3D6C6), NSColor(hex: 0xE2C49A, alpha: 0.22))
    static let lockIcon = Color.adaptive(0x8A6440, 0xD9B98C)

    // MIDI renderings
    static let sourceBackground = Color.adaptive(0xF1E8DC, 0x0F1A2D)
    static let sourceBorder = Color.adaptive(0xD3C1AA, 0x3C5272)
    static let takeBackground = Color.adaptive(0xF7F2EC, 0x0E1829)
    static let takeBorder = Color.adaptive(0xD3C1AA, 0x34486A)
    static let selectedBackground = Color.adaptive(0xEAF1FA, 0x12294A)
    static let selectedBorder = Color.adaptive(0x24589A, 0x5B92D6)
    static let noteFill = Color.adaptive(0xC9DDF3, 0xE2C49A)
    static let noteOutline = Color.adaptive(0x1F4E86, 0x8A6440)
    static let referenceNote = Color.adaptive(0xC9DDF3, 0x9ABDEA)
    static let referenceOutline = Color.adaptive(0x1F4E86, 0x1F4E86)
    static let selectedNote = Color.adaptive(0x1F4E86, 0xB07A45)
    static let chordAccent = Color.adaptive(0x8A420C, 0xF0AA65)
    static let chordAccentText = Color.adaptive(0xFFFFFF, 0x2B2520)
    static let chordNote = Color.adaptive(0xF5DCC2, 0xE2C49A)
    static let chordOutline = Color.adaptive(0x8A420C, 0x8A6440)

    static func accent(for mode: CreateMode) -> Color { mode == .chords ? chordAccent : accent }
    static func accentText(for mode: CreateMode) -> Color { mode == .chords ? chordAccentText : .white }

    // File tiles
    static let importTile = Color.adaptive(NSColor(hex: 0x8A6440, alpha: 0.14), NSColor(hex: 0xD9B98C, alpha: 0.18))
    static let importIcon = Color.adaptive(0x8A6440, 0xD9B98C)
    static let exportTile = Color.adaptive(NSColor(hex: 0x2D6CB5, alpha: 0.14), NSColor(hex: 0x5B9BE6, alpha: 0.18))
    static let exportIcon = Color.adaptive(0x2D6CB5, 0x8DB8EE)
}

// MARK: - Liquid Glass surface (macOS 26) with a translucent fallback

struct GlassSurface: ViewModifier {
    let radius: CGFloat
    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            content
                .glassEffect(.regular, in: shape)
                .overlay(shape.strokeBorder(Theme.glassEdge, lineWidth: 2))
        } else {
            fallback(content, shape)
        }
        #else
        fallback(content, shape)
        #endif
    }

    private func fallback(_ content: Content, _ shape: RoundedRectangle) -> some View {
        content
            .background(.ultraThinMaterial, in: shape)
            .background(Theme.glassFallback, in: shape)
            .overlay(shape.strokeBorder(Theme.glassEdge, lineWidth: 2))
            .shadow(color: .black.opacity(0.12), radius: 14, y: 6)
    }
}

extension View {
    func glassSurface(radius: CGFloat) -> some View { modifier(GlassSurface(radius: radius)) }
}

// MARK: - Main window

struct ContentView: View {
    @ObservedObject var model: AppModel
    @ObservedObject private var setup: ModelSetup
    @State private var dropTargeted = false
    @State private var referenceDropTarget = ReferenceDropTarget()
    private let labelWidth: CGFloat = 88
    private let chipWidth: CGFloat = 140

    init(model: AppModel) {
        self.model = model
        self.setup = model.modelSetup
    }

    var body: some View {
        HStack(spacing: 0) {
            ControlPanel(model: model)
                .frame(width: 288)
                .padding(8)
            VStack(alignment: .leading, spacing: 10) {
                if let error = model.errorMessage { errorBanner(error) }
                if setup.phase == .available {
                    ruler
                    referenceRow
                    ScrollView {
                        VStack(alignment: .leading, spacing: 10) {
                            if model.takes.isEmpty {
                                Text(model.asset == nil ? "Import MIDI, then choose Generate."
                                                        : "Generated takes will appear here.")
                                    .font(.callout).foregroundStyle(Theme.secondary)
                                    .padding(.leading, labelWidth + 12).padding(.top, 8)
                            }
                            ForEach(model.takes) { take in takeRow(take) }
                        }
                    }
                } else {
                    ModelSetupView(setup: setup)
                }
            }
            .padding(EdgeInsets(top: 14, leading: 10, bottom: 14, trailing: 18))
        }
        .background(Theme.window)
        .foregroundStyle(Theme.text)
        .tint(Theme.accent)
        .toolbar {
            ToolbarItem(placement: .principal) {
                CreateSwitch(model: model)
            }
        }
        .navigationTitle(model.asset.map { ($0.filename as NSString).deletingPathExtension } ?? appName)
        .navigationSubtitle(subtitle)
        .alert(model.pendingReferenceChange?.title ?? "",
               isPresented: Binding(get: { model.pendingReferenceChange != nil },
                                    set: { if !$0 { model.pendingReferenceChange = nil } }),
               presenting: model.pendingReferenceChange) { change in
            Button("Cancel", role: .cancel) {}
            Button(change.action) { model.confirmReferenceChange(change) }
                .keyboardShortcut(.defaultAction)
        } message: { change in
            Text(change.message)
        }
    }

    private var subtitle: String {
        if setup.phase != .available { return "Model Setup" }
        guard let asset = model.asset else { return "Import MIDI" }
        return "\(asset.bars) bars · 4/4 · \(asset.tempoBPM.formatted(.number.precision(.fractionLength(0...2)))) BPM"
    }

    private var bars: Int { model.asset?.bars ?? 8 }

    private func errorBanner(_ error: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
            Text(error).font(.callout).textSelection(.enabled)
            Spacer(minLength: 4)
            Button { model.errorMessage = nil } label: { Image(systemName: "xmark") }
                .buttonStyle(.plain).accessibilityLabel("Dismiss message")
        }
        .padding(12)
        .background(Color.orange.opacity(0.1), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var ruler: some View {
        HStack(spacing: 12) {
            Color.clear.frame(width: labelWidth, height: 1)
            HStack(spacing: 0) {
                ForEach(1...bars, id: \.self) { bar in
                    Text("\(bar)").font(.caption2).foregroundStyle(Theme.secondary)
                        .padding(.leading, 4).frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            Color.clear.frame(width: chipWidth, height: 1).padding(.leading, 4)
        }
        .frame(height: 20)
        .accessibilityHidden(true)
    }

    private var referenceRow: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Label("Reference", systemImage: "lock.fill")
                    .labelStyle(LockLabelStyle())
                    .font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.sectionLabel)
                Text("Locked").font(.caption).foregroundStyle(Theme.secondary)
                playButton()
            }
            .frame(width: labelWidth, height: 58, alignment: .leading)

            VStack(alignment: .leading, spacing: 5) {
                Group {
                    if model.asset != nil {
                        RollView(notes: model.sourceNotes, beats: Double(bars * 4), fill: Theme.referenceNote,
                                 outline: Theme.referenceOutline, background: Theme.sourceBackground,
                                 border: dropTargeted ? Theme.accent : Theme.sourceBorder, noteHeight: 7,
                                 playhead: model.playingRowID == nil ? nil : model.playbackFraction,
                                 playheadColor: model.creation == .chords ? Theme.text : .orange)
                    } else {
                        emptySource
                    }
                }
                .overlay {
                    ReferenceDropSurface(enabled: model.engineReady && !model.busy,
                                         targeted: $dropTargeted, target: referenceDropTarget,
                                         receive: receiveReferenceDrop)
                }
                sourceDetails
            }
            .frame(maxWidth: .infinity)
            .help("Drop a MIDI file or take here")

            FileChip(title: "Import",
                     symbol: "square.and.arrow.down", tile: Theme.importTile, icon: Theme.importIcon) {
                model.openMIDI()
            }
            .disabled(!model.engineReady || model.busy)
            .padding(.leading, 4)
        }
        .padding(.bottom, 8)
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.rowRule).frame(height: 1) }
    }

    private func receiveReferenceDrop(_ url: URL) -> Bool {
        guard model.engineReady, !model.busy,
              ["mid", "midi"].contains(url.pathExtension.lowercased()) else { return false }
        if let take = model.take(atDroppedURL: url) {
            model.requestPromotion(take)
        } else {
            Task { await model.importMIDI(url, confirmDroppedModeSwitch: true) }
        }
        return true
    }

    private var emptySource: some View {
        RoundedRectangle(cornerRadius: 10, style: .continuous)
            .fill(dropTargeted ? Theme.accent.opacity(0.08) : Theme.sourceBackground)
            .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(dropTargeted ? Theme.accent : Theme.sourceBorder,
                              style: StrokeStyle(lineWidth: 2, dash: [6, 4])))
            .overlay(
                Text("Drop a MIDI file here")
                    .font(.callout.weight(.medium)).foregroundStyle(Theme.secondary)
            )
            .frame(height: 58)
            .accessibilityLabel("MIDI import drop area")
    }

    @ViewBuilder private var sourceDetails: some View {
        if let asset = model.asset {
            HStack(spacing: 6) {
                Text(asset.filename).lineLimit(1).truncationMode(.middle)
                Text("\(asset.bars) bars · 4/4 · \(asset.tempoBPM.formatted(.number.precision(.fractionLength(0...2)))) BPM")
                    .fixedSize()
                if model.creation == .chords, let key = model.detectedKey {
                    Text("· Key \(key)").fixedSize()
                }
                Spacer(minLength: 2)
                HStack(spacing: 4) {
                    Text("Detected: \(model.creation.opposite.title) ·")
                    Button("Change") { model.changeCreation(to: model.creation.opposite) }
                        .buttonStyle(.link)
                        .foregroundStyle(Theme.accent(for: model.creation))
                        .tint(Theme.accent(for: model.creation))
                        .disabled(model.busy)
                }
                .fixedSize()
            }
            .font(.caption).foregroundStyle(Theme.secondary)
            if asset.tracks.count > 1 {
                Picker("Reference track", selection: $model.selectedTrack) {
                    ForEach(asset.tracks) { track in
                        Text("\(track.name) · \(track.noteCount) notes").tag(track.id)
                    }
                }
                .labelsHidden().controlSize(.small).frame(maxWidth: 220).disabled(model.busy)
            }
            ForEach(asset.warnings, id: \.self) { warning in
                Text(warning).font(.caption).foregroundStyle(Theme.secondary)
            }
        } else {
            HStack(spacing: 6) {
                Text("4 or 8 complete bars · 4/4 · constant tempo · Try:").foregroundStyle(Theme.secondary)
                Button("4 bars") { model.example(bars: 4) }
                Text("·").foregroundStyle(Theme.secondary)
                Button("8 bars") { model.example(bars: 8) }
            }
            .font(.caption).buttonStyle(.link).disabled(!model.engineReady || model.busy)
        }
    }

    private func takeRow(_ take: MIDITake) -> some View {
        let selected = take.id == model.selectedTakeID
        let chordTake = take.creation == .chords
        let accent = Theme.accent(for: take.creation)
        return HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Button { model.selectedTakeID = take.id } label: {
                    Text("Take \(take.name)").font(.system(size: 13, weight: .semibold))
                }
                .buttonStyle(.plain)
                .foregroundStyle(selected ? accent : Theme.text)
                .accessibilityAddTraits(selected ? .isSelected : [])
                Text(take.sourceDescription).font(.system(size: 10)).foregroundStyle(Theme.secondary)
                playButton(take)
            }
            .frame(width: labelWidth, height: 58, alignment: .leading)

            VStack(alignment: .leading, spacing: 5) {
                RollView(notes: take.notes, beats: Double(take.stats.bars * 4),
                         fill: selected ? (chordTake ? accent : Theme.selectedNote) : (chordTake ? Theme.chordNote : Theme.noteFill),
                         outline: selected ? (chordTake ? accent : Theme.selectedNote) : (chordTake ? Theme.chordOutline : Theme.noteOutline),
                         background: selected && !chordTake ? Theme.selectedBackground : Theme.takeBackground,
                         border: selected ? (chordTake ? accent : Theme.selectedBorder) : Theme.takeBorder, noteHeight: 8,
                         playhead: model.playingRowID == take.id ? model.playbackFraction : nil,
                         playheadColor: chordTake ? Theme.text : .orange)
                    .overlay {
                        TakeDragSurface(select: { model.selectedTakeID = take.id },
                                        file: { model.dragFile(for: take) }) { point, window in
                            if model.engineReady, !model.busy, referenceDropTarget.contains(point, in: window) {
                                model.requestPromotion(take)
                            }
                        }
                    }
                    .help("Drag to Reference, Finder or DAW")
                    .accessibilityHint("Drag to Reference, Finder or DAW")
                if let names = take.chordNames, let perBar = take.settings.chordsPerBar {
                    HStack(spacing: 0) {
                        ForEach(0..<take.stats.bars, id: \.self) { bar in
                            HStack(spacing: 0) {
                                ForEach(0..<perBar, id: \.self) { slot in
                                    let index = bar * perBar + slot
                                    if index < names.count {
                                        Text(names[index])
                                            .frame(maxWidth: .infinity)
                                            .lineLimit(1).minimumScaleFactor(0.75)
                                    }
                                }
                            }
                            .frame(maxWidth: .infinity)
                        }
                    }
                    .font(.caption.weight(selected ? .bold : .regular))
                    .foregroundStyle(selected ? accent : Theme.secondary)
                }
                HStack(spacing: 8) {
                    Text(description(for: take)).help(adjustmentNote(for: take))
                    Spacer(minLength: 8)
                    Label("Drag to Reference, Finder or DAW", systemImage: "hand.point.up.left")
                        .labelStyle(.titleAndIcon)
                }
                .font(.caption).foregroundStyle(Theme.secondary)
            }
            .frame(maxWidth: .infinity)

            FileChip(title: "Save",
                     symbol: "waveform", tile: Theme.exportTile, icon: Theme.exportIcon) {
                model.exportTake(take)
            }
            .padding(.leading, 4)
            .help("Save Take \(take.name) as \(take.exportName)")
            .accessibilityLabel("Save Take \(take.name)")
        }
        .contentShape(Rectangle())
        .contextMenu {
            Button("Use as Reference") { model.requestPromotion(take) }
                .disabled(!model.engineReady || model.busy)
            Button("Export MIDI…") { model.exportTake(take) }
            Button("Show in Finder") { model.revealTake(take) }
        }
    }

    private func playButton(_ take: MIDITake? = nil) -> some View {
        let row = take?.id ?? "original"
        let active = model.playingRowID == row || model.preparingRowID == row
        return Button { model.play(take) } label: {
            Image(systemName: active ? "stop.fill" : "play.fill")
                .font(.system(size: 10, weight: .semibold))
                .frame(width: 22, height: 18)
        }
        .buttonStyle(.plain)
        .foregroundStyle(active ? Color.orange : Theme.accent)
        .disabled(model.asset == nil || !model.engineReady || model.importing)
        .accessibilityLabel("\(active ? "Stop" : "Play") \(take.map { "Take \($0.name) with Reference \($0.creation.opposite.rawValue)" } ?? "Reference")")
        .help(take == nil ? "Audition Reference" : "Audition take with Reference")
    }

    /// e.g. "Piano-like, 19 notes, 8 bars" — the influence names the conditioning, not a real instrument.
    private func description(for take: MIDITake) -> String {
        let likeName: String
        switch take.influence {
        case "Acoustic piano": likeName = "Piano-like"
        default: likeName = "\(take.influence)-like"
        }
        if let names = take.chordNames {
            return "\(likeName), \(take.settings.style?.capitalized ?? "Sustained"), \(names.count) chords"
        }
        return "\(likeName), \(take.stats.noteCount) notes, \(take.stats.bars) bars"
    }

    private func adjustmentNote(for take: MIDITake) -> String {
        var parts: [String] = []
        if take.stats.trimmedNotes > 0 {
            parts.append("\(take.stats.trimmedNotes) \(take.stats.trimmedNotes == 1 ? "note was" : "notes were") shortened at the end to fit the clip.")
        }
        if take.stats.overlapRepairs > 0 {
            parts.append("\(take.stats.overlapRepairs) repeated-pitch \(take.stats.overlapRepairs == 1 ? "overlap was" : "overlaps were") shortened for reliable MIDI playback.")
        }
        if let count = take.stats.singleLineOverlapRepairs, count > 0 {
            parts.append("\(count) \(count == 1 ? "note was" : "notes were") shortened to avoid sustained overlaps in Single-line mode.")
        }
        return parts.joined(separator: " ")
    }
}

/// Publishes a real file URL on the native dragging pasteboard so the same
/// take can be dropped back into this window, Finder or a DAW.
private struct TakeDragSurface: NSViewRepresentable {
    let select: () -> Void
    let file: () -> URL
    let unhandledDrop: (NSPoint, NSWindow?) -> Void

    func makeNSView(context: Context) -> DragView {
        let view = DragView()
        view.setAccessibilityElement(false)
        return view
    }

    func updateNSView(_ view: DragView, context: Context) {
        view.selectTake = select
        view.takeFile = file
        view.unhandledDrop = unhandledDrop
    }

    final class DragView: NSView, NSDraggingSource {
        var selectTake: (() -> Void)?
        var takeFile: (() -> URL)?
        var unhandledDrop: ((NSPoint, NSWindow?) -> Void)?
        private var startPoint: NSPoint?

        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func mouseDown(with event: NSEvent) {
            startPoint = event.locationInWindow
            selectTake?()
        }

        override func mouseDragged(with event: NSEvent) {
            guard let startPoint, let takeFile else { return }
            let location = event.locationInWindow
            guard hypot(location.x - startPoint.x, location.y - startPoint.y) >= 3 else { return }
            self.startPoint = nil
            let url = takeFile()
            let item = NSDraggingItem(pasteboardWriter: url as NSURL)
            let local = convert(location, from: nil)
            let icon = NSWorkspace.shared.icon(for: .midi)
            item.setDraggingFrame(NSRect(x: local.x - 16, y: local.y - 16, width: 32, height: 32), contents: icon)
            beginDraggingSession(with: [item], event: event, source: self)
        }

        override func mouseUp(with event: NSEvent) { startPoint = nil }

        func draggingSession(_ session: NSDraggingSession,
                             sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation { .copy }

        func draggingSession(_ session: NSDraggingSession, endedAt screenPoint: NSPoint, operation: NSDragOperation) {
            // Some same-window drops end without an AppKit destination. The
            // source can still confirm a drop released on its own Reference.
            if operation.isEmpty { unhandledDrop?(screenPoint, window) }
        }
    }
}

@MainActor
private final class ReferenceDropTarget {
    weak var view: NSView?

    func contains(_ screenPoint: NSPoint, in sourceWindow: NSWindow?) -> Bool {
        guard let view, let destination = view.window, destination === sourceWindow, destination.isKeyWindow else {
            return false
        }
        let point = view.convert(destination.convertPoint(fromScreen: screenPoint), from: nil)
        return view.bounds.contains(point)
    }
}

/// A native file drop target so in-window drags and Finder drags use the same
/// pasteboard URL. It covers only the rendering, leaving row controls exposed.
private struct ReferenceDropSurface: NSViewRepresentable {
    let enabled: Bool
    @Binding var targeted: Bool
    let target: ReferenceDropTarget
    let receive: (URL) -> Bool

    func makeNSView(context: Context) -> DropView {
        let view = DropView()
        view.registerForDraggedTypes([.fileURL, .URL])
        view.setAccessibilityElement(false)
        target.view = view
        return view
    }

    func updateNSView(_ view: DropView, context: Context) {
        view.acceptsDrop = enabled
        view.targetChanged = { targeted = $0 }
        view.receive = receive
    }

    final class DropView: NSView {
        var acceptsDrop = false
        var targetChanged: ((Bool) -> Void)?
        var receive: ((URL) -> Bool)?

        private func midiURL(from dragging: NSDraggingInfo) -> URL? {
            let options: [NSPasteboard.ReadingOptionKey: Any] = [.urlReadingFileURLsOnly: true]
            let urls = dragging.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: options) as? [URL]
            return urls?.first { ["mid", "midi"].contains($0.pathExtension.lowercased()) }
        }

        override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
            draggingUpdated(sender)
        }

        override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
            let valid = prepareForDragOperation(sender)
            targetChanged?(valid)
            return valid ? .copy : []
        }

        override func draggingExited(_ sender: NSDraggingInfo?) { targetChanged?(false) }

        override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
            acceptsDrop && midiURL(from: sender) != nil
        }

        override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
            targetChanged?(false)
            guard acceptsDrop, let url = midiURL(from: sender) else { return false }
            return receive?(url) ?? false
        }
    }
}

struct CreateSwitch: View {
    @ObservedObject var model: AppModel

    private var selection: Binding<CreateMode> {
        Binding(get: { model.creation }, set: { model.requestToolbarSwitch(to: $0) })
    }

    var body: some View {
        HStack(spacing: 7) {
            Text("Create:").font(.callout.weight(.medium))
            HStack(spacing: 1) {
                ForEach(CreateMode.allCases, id: \.self) { mode in
                    let selected = model.creation == mode
                    Button { model.requestToolbarSwitch(to: mode) } label: {
                        Text(mode.title)
                            .font(.system(size: 12, weight: .semibold))
                            .padding(.horizontal, 12).padding(.vertical, 4)
                            .foregroundStyle(selected ? Theme.accentText(for: mode) : Theme.text)
                            .background(selected ? Theme.accent(for: mode) : .clear, in: Capsule())
                            .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .onMoveCommand { direction in
                        if direction == .left { model.requestToolbarSwitch(to: .melody) }
                        if direction == .right { model.requestToolbarSwitch(to: .chords) }
                    }
                }
            }
            .padding(2)
            .background(Theme.secondary.opacity(0.13), in: Capsule())
        }
        .fixedSize()
        .accessibilityRepresentation {
            Picker("Create", selection: selection) {
                ForEach(CreateMode.allCases, id: \.self) { mode in Text(mode.title).tag(mode) }
            }
            .pickerStyle(.segmented)
        }
        .disabled(model.busy)
    }
}

struct LockLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 5) {
            configuration.icon.font(.system(size: 10, weight: .semibold)).foregroundStyle(Theme.lockIcon)
            configuration.title
        }
    }
}

// MARK: - MIDI rendering

struct RollView: View {
    let notes: [RollNote]
    let beats: Double
    let fill: Color
    let outline: Color
    let background: Color
    let border: Color
    let noteHeight: CGFloat
    var playhead: Double? = nil
    var playheadColor: Color = .orange

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        Canvas { context, size in
            let barCount = max(1, Int((beats / 4).rounded()))
            for bar in 1..<max(2, barCount) where bar < barCount {
                let x = (size.width * CGFloat(bar) / CGFloat(barCount)).rounded()
                context.fill(Path(CGRect(x: x, y: 0, width: 1, height: size.height)), with: .color(Theme.grid))
            }
            guard !notes.isEmpty, beats > 0 else { return }
            let low = notes.map(\.pitch).min() ?? 60
            let high = max(low + 1, notes.map(\.pitch).max() ?? 72)
            let usable = max(1, size.height - 16 - noteHeight)
            for note in notes where note.start < beats {
                let x = size.width * CGFloat(note.start / beats) + 1
                let end = min(note.start + note.length, beats)
                let width = max(4, size.width * CGFloat((end - note.start) / beats) - 2)
                let y = 8 + usable * (1 - CGFloat(note.pitch - low) / CGFloat(high - low))
                let rect = CGRect(x: x, y: y, width: width, height: noteHeight)
                let path = Path(roundedRect: rect, cornerRadius: noteHeight / 2)
                context.fill(path, with: .color(fill))
                context.stroke(path, with: .color(outline), lineWidth: 1)
            }
        }
        .frame(height: 58)
        .background(background, in: shape)
        .overlay(shape.strokeBorder(border, lineWidth: 2))
        .overlay {
            if let playhead {
                GeometryReader { geometry in
                    Rectangle().fill(playheadColor)
                        .frame(width: 1.5, height: geometry.size.height)
                        .offset(x: max(0, min(geometry.size.width - 1.5, geometry.size.width * playhead)))
                }
                .allowsHitTesting(false)
                .accessibilityHidden(true)
            }
        }
        .clipShape(shape)
        .accessibilityLabel("\(notes.count) notes")
    }
}

// MARK: - Import / export tiles

struct FileChip: View {
    let title: String
    let symbol: String
    let tile: Color
    let icon: Color
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: symbol)
                    .font(.system(size: 16, weight: .semibold)).foregroundStyle(icon)
                    .frame(width: 36, height: 36)
                    .background(tile, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                Text(title).font(.system(size: 14, weight: .bold)).foregroundStyle(Theme.text).lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.leading, 10).padding(.trailing, 12)
            .frame(width: 140, height: 58)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .glassSurface(radius: 16)
    }
}

// MARK: - MIDI GPT panel

struct ControlPanel: View {
    @ObservedObject var model: AppModel
    @State private var advancedOpen = false
    @State private var chordAdvancedOpen = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: model.creation == .chords ? 10 : 12) {
                HStack(spacing: 8) {
                    Image(systemName: "waveform")
                        .font(.system(size: 13, weight: .bold)).foregroundStyle(.white)
                        .frame(width: 26, height: 26)
                        .background(Theme.headingTile, in: RoundedRectangle(cornerRadius: 8))
                    Text(appName).font(.system(size: 15, weight: .bold))
                }
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isHeader)

                StatusBadge(model: model, setup: model.modelSetup)

                if model.creation == .chords {
                    chordGenerationBox
                    generateButton.frame(maxWidth: .infinity)
                    iterationsBox
                    iterateButton
                } else {
                    melodyControls
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 14)
        }
        .scrollIndicators(.hidden)
        .frame(maxHeight: .infinity, alignment: .top)
        .glassSurface(radius: 22)
    }

    private var melodyControls: some View {
        Group {
                Label("Expressive timing & dynamics on", systemImage: "sparkles")
                    .font(.caption).foregroundStyle(Theme.secondary)

                VStack(alignment: .leading, spacing: 6) {
                    ParameterLabel(title: "Instrumental Influence", explanation: "Shapes each generated melody for this instrument. Playback sound is set in Preferences.")
                        .font(.system(size: 12, weight: .medium))
                    Picker("Instrumental Influence", selection: $model.influence) {
                        ForEach(AppModel.instruments, id: \.0) { item in Text(item.1).tag(item.0) }
                    }
                    .labelsHidden()
                    .help("Choose the instrument for each generated take. Iterations inherit their source take's instrument.")
                }
                .disabled(controlsDisabled)

                Rectangle().fill(Theme.divider).frame(height: 1)
                VStack(alignment: .leading, spacing: 7) {
                    Button {
                        withAnimation(.easeInOut(duration: 0.15)) { advancedOpen.toggle() }
                    } label: {
                        Label("Advanced", systemImage: advancedOpen ? "chevron.down" : "chevron.right")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(Theme.sectionLabel)
                    }
                    .buttonStyle(.plain)
                    .accessibilityValue(advancedOpen ? "Expanded" : "Collapsed")
                    if advancedOpen {
                        Group {
                            SliderRow(title: "Temperature", value: $model.temperature, range: 0.6...1.4, step: 0.1,
                                      display: model.temperature.formatted(.number.precision(.fractionLength(1))),
                                      footer: ("Predictable", "Varied"),
                                      note: "Controls variety in each generated melody. Higher values are less predictable.")
                            changeAmountSlider
                            SliderRow(title: "Silence", value: $model.silence, range: 0...9, step: 1,
                                      display: "\(Int(model.silence) * 10)%",
                                      note: "Approximate rest preference for each generated melody. Higher values encourage more space.")
                            SliderRow(title: "Polyphony", value: $model.polyphonyLevel, range: 0...2, step: 1,
                                      display: AppModel.polyphonyLabels[Int(model.polyphonyLevel)],
                                      note: "Increasing Max Notes gives the model more flexibility to generate polyphony.",
                                      ticks: AppModel.polyphonyLabels)
                            SliderRow(title: "Max Notes per Bar", value: $model.maxNotes, range: 1...32, step: 1,
                                      display: "\(Int(model.maxNotes))",
                                      note: "Maximum notes starting per bar in each generated melody; fewer may be generated.")
                        }
                        .disabled(controlsDisabled)
                    } else {
                        Text("Temp \(model.temperature.formatted(.number.precision(.fractionLength(1)))) · Change \(model.remixAmount.formatted(.number.precision(.fractionLength(1)))) · Max \(Int(model.maxNotes)) · Silence \(Int(model.silence) * 10)%")
                            .font(.system(size: 10)).foregroundStyle(Theme.secondary)
                            .lineLimit(1)
                    }
                }

                takesSlider.disabled(controlsDisabled)

                generateButton.frame(maxWidth: .infinity)
                iterationsBox
                iterateButton
        }
    }

    private var takesSlider: some View {
        SliderRow(title: "Takes", value: $model.generationCount, range: 1...4, step: 1,
                  display: "\(Int(model.generationCount))", note: takesDescription, ticks: ["1", "2", "3", "4"])
    }

    private var changeAmountSlider: some View {
        SliderRow(title: "Change Amount", value: $model.remixAmount, range: 0.1...1.0, step: 0.1,
                  display: model.remixAmount.formatted(.number.precision(.fractionLength(1))),
                  note: model.creation == .chords
                    ? "Sets how much of a take can change. With Vary Chords on, it also determines how many chord slots are replanned."
                    : "Each note may change about \(Int((model.remixAmount * 100).rounded()))% from other notes on the bar; fewer may actually change.")
            .tint(Theme.accent(for: model.creation))
    }

    private var chordGenerationBox: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Generation").font(.system(size: 13, weight: .semibold)).accessibilityAddTraits(.isHeader)
            HStack(alignment: .top, spacing: 8) {
                field("Influence") {
                    Picker("Influence", selection: $model.chordInfluence) {
                        ForEach(AppModel.instruments, id: \.0) { item in Text(item.1).tag(item.0) }
                    }
                }
                field("Key") {
                    Picker("Key", selection: $model.chordKey) {
                        Text("Auto").tag("auto")
                        Section("Major") { ForEach(AppModel.majorKeys, id: \.self) { Text($0).tag($0) } }
                        Section("Minor") { ForEach(AppModel.minorKeys, id: \.self) { Text($0).tag($0) } }
                    }
                }
            }
            HStack(alignment: .top, spacing: 8) {
                field("Chords per bar") {
                    Picker("Chords per bar", selection: $model.chordsPerBar) {
                        Text("1").tag(1)
                        Text("2").tag(2)
                    }
                    .pickerStyle(.segmented)
                }
                field("Ending") {
                    Picker("Ending", selection: $model.ending) {
                        Text("Resolve").tag("resolve")
                        Text("Open").tag("open")
                    }
                }
            }
            HStack(alignment: .top, spacing: 8) {
                field("Style") {
                    Picker("Style", selection: $model.chordStyle) {
                        Text("Sustained").tag("sustained")
                        Text("Rhythmic").tag("rhythmic")
                    }
                }
                field("Complexity") {
                    Picker("Complexity", selection: $model.complexity) {
                        Text("Simple").tag("simple")
                        Text("Moderate").tag("moderate")
                        Text("Colorful").tag("colorful")
                    }
                }
            }
            Rectangle().fill(Theme.divider).frame(height: 1)
            Button {
                withAnimation(.easeInOut(duration: 0.15)) { chordAdvancedOpen.toggle() }
            } label: {
                Label("Advanced", systemImage: chordAdvancedOpen ? "chevron.down" : "chevron.right")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Theme.sectionLabel)
            }
            .buttonStyle(.plain)
            .accessibilityValue(chordAdvancedOpen ? "Expanded" : "Collapsed")
            if chordAdvancedOpen {
                SliderRow(title: "Temperature", value: $model.chordTemperature, range: 0.6...1.4, step: 0.1,
                          display: model.chordTemperature.formatted(.number.precision(.fractionLength(1))),
                          note: "Higher values allow more variety in the generated voicings.")
                    .tint(Theme.chordAccent)
                SliderRow(title: "Voicing", value: $model.voicing, range: 3...5, step: 1,
                          display: "\(Int(model.voicing))", note: "Targets this many voices. Additional voices can double triad tones.")
                    .tint(Theme.chordAccent)
            } else {
                Text("Temperature \(model.chordTemperature.formatted(.number.precision(.fractionLength(1)))) · Voicing \(Int(model.voicing))")
                    .font(.caption).foregroundStyle(Theme.secondary)
            }
        }
        .controlSize(.small)
        .modifier(ParameterBox())
        .disabled(controlsDisabled)
    }

    private func field(_ title: String, @ViewBuilder content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.system(size: 12, weight: .medium)).accessibilityHidden(true)
            content().labelsHidden().frame(maxWidth: .infinity)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var iterationsBox: some View {
        let chordMode = model.creation == .chords
        return VStack(alignment: .leading, spacing: chordMode ? 8 : 10) {
            Text("Iterations").font(.system(size: 13, weight: .semibold))
                .accessibilityAddTraits(.isHeader)
            if chordMode { takesSlider.tint(Theme.chordAccent) }
            HStack(spacing: 6) {
                Picker("Iteration strategy", selection: $model.iterationStrategy) {
                    Text("Chain").tag("chain")
                    Text("Fan").tag("fan")
                }
                .pickerStyle(.segmented).labelsHidden()
                ParameterHelp(title: "Chain / Fan", explanation: "Chain builds on each result; Fan makes alternatives from the same starting take.")
            }
            if chordMode { changeAmountSlider }
            if chordMode {
                HStack(alignment: .top, spacing: 8) {
                    field("Remix") { remixPicker }
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 4) {
                            Text("Vary Chords").font(.system(size: 12, weight: .medium))
                                .fixedSize().accessibilityHidden(true)
                            Toggle("Vary Chords", isOn: $model.varyChords)
                                .labelsHidden().toggleStyle(.switch).controlSize(.mini)
                                .tint(Theme.chordAccent)
                        }
                        .frame(height: 18, alignment: .leading)
                        Text(model.varyChords ? "Chords may change" : "Same chords")
                            .font(.caption2).foregroundStyle(Theme.secondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                HStack {
                    ParameterLabel(title: "Remix", explanation: "Pitch changes pitches only. Full also changes note lengths. Both keep note count and start times.")
                        .font(.system(size: 12, weight: .medium))
                    remixPicker
                }
            }
        }
        .modifier(ParameterBox())
        .disabled(controlsDisabled)
    }

    private var remixPicker: some View {
        Picker("Remix", selection: $model.remixMode) {
            Text("Pitch").tag("pitch")
            Text("Full").tag("full")
        }
        .pickerStyle(.segmented).labelsHidden()
        .help("Pitch varies pitches. Full varies pitches and note lengths. Both keep start times and note count.")
    }

    private var iterateButton: some View {
        Button("Iterate from \(model.selectedTake?.name ?? "—")") { model.iterate() }
            .buttonStyle(CapsuleButtonStyle(
                fill: model.takes.isEmpty ? secondaryFill : (model.creation == .chords ? Theme.chordAccent : Theme.generate),
                text: model.takes.isEmpty ? Theme.text : Theme.accentText(for: model.creation)))
            .modifier(DefaultAction(enabled: !model.takes.isEmpty))
            .disabled(controlsDisabled || model.selectedTake == nil)
            .frame(maxWidth: .infinity)
    }

    private var controlsDisabled: Bool { !model.engineReady || model.busy }
    private var secondaryFill: Color { Theme.secondary.opacity(0.15) }
    private var takesDescription: String {
        let count = Int(model.generationCount)
        if model.creation == .chords { return "Generate and Iterate each produce \(count) \(count == 1 ? "take" : "takes")." }
        if count == 1 { return "Generate: 1 new melody. Iterate: 1 variation." }
        return "Generate: \(count) independent melodies from the Reference chords. Iterate: \(count) variations."
    }

    @ViewBuilder private var generateButton: some View {
        if model.generating {
            Button(model.cancelling ? "Cancelling…" : "Cancel") { model.cancel() }
                .buttonStyle(CapsuleButtonStyle(fill: secondaryFill, text: Theme.text))
                .disabled(model.cancelling)
                .frame(width: 170)
        } else {
            Button { model.generate() } label: { Label("Generate", systemImage: "sparkles") }
                .buttonStyle(CapsuleButtonStyle(fill: model.takes.isEmpty ? Theme.generate : secondaryFill,
                                               text: model.takes.isEmpty ? .white : Theme.text))
                .modifier(DefaultAction(enabled: model.takes.isEmpty))
                .disabled(controlsDisabled || model.asset == nil)
                .frame(width: 170)
        }
    }
}

struct ParameterBox: ViewModifier {
    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 12)
        content.padding(12)
            .background(Theme.sourceBackground.opacity(0.6), in: shape)
            .overlay(shape.strokeBorder(Theme.divider, lineWidth: 1))
    }
}

struct DefaultAction: ViewModifier {
    let enabled: Bool
    @ViewBuilder func body(content: Content) -> some View {
        if enabled { content.keyboardShortcut(.defaultAction) }
        else { content }
    }
}

struct CapsuleButtonStyle: ButtonStyle {
    let fill: Color
    let text: Color
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(text)
            .frame(maxWidth: .infinity).frame(height: 36)
            .background(fill, in: Capsule())
            .overlay(Capsule().strokeBorder(.white.opacity(0.3), lineWidth: 1))
            .shadow(color: .black.opacity(configuration.isPressed ? 0.05 : 0.18), radius: 6, y: 3)
            .opacity(isEnabled ? (configuration.isPressed ? 0.85 : 1) : 0.45)
            .contentShape(Capsule())
    }
}

struct SliderRow: View {
    @Environment(\.controlSize) private var controlSize
    let title: String
    @Binding var value: Double
    let range: ClosedRange<Double>
    let step: Double
    let display: String
    var footer: (String, String)? = nil
    var note: String? = nil
    var ticks: [String]? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                if let note {
                    ParameterLabel(title: title, explanation: note)
                        .font(.system(size: 12, weight: .medium))
                } else {
                    Text(title).font(.system(size: 12, weight: .medium))
                }
                Spacer()
                Text(display).font(.caption).monospacedDigit().foregroundStyle(Theme.secondary)
            }
            Slider(value: $value, in: range, step: step) { Text(title) }
                .labelsHidden()
                .accessibilityValue(display)
            if let ticks, !ticks.isEmpty {
                tickLabels(ticks)
            }
            if let footer {
                HStack { Text(footer.0); Spacer(); Text(footer.1) }.font(.caption).foregroundStyle(Theme.secondary)
            }
        }
    }

    @MainActor
    private static let thumbRadii: [NSControl.ControlSize: CGFloat] = {
        let sizes: [NSControl.ControlSize] = [.mini, .small, .regular, .large]
        return Dictionary(uniqueKeysWithValues: sizes.map { size in
            let slider = NSSlider(value: 0, minValue: 0, maxValue: 1, target: nil, action: nil)
            slider.controlSize = size
            slider.numberOfTickMarks = 2
            return (size, slider.knobThickness / 2)
        })
    }()

    private var thumbRadius: CGFloat {
        let size: NSControl.ControlSize
        switch controlSize {
        case .mini: size = .mini
        case .small: size = .small
        case .large: size = .large
        default: size = .regular
        }
        return Self.thumbRadii[size] ?? 0
    }

    private func tickLabels(_ ticks: [String]) -> some View {
        let lines = ticks.contains { $0.contains(" ") } ? 2 : 1
        return Text("0")
            .lineLimit(lines, reservesSpace: true)
            .hidden()
            .frame(maxWidth: .infinity)
            .overlay {
                GeometryReader { geometry in
                    let width = geometry.size.width
                    let inset = min(thumbRadius, width / 2)
                    let trackWidth = width - 2 * inset
                    let interval = trackWidth / CGFloat(max(1, ticks.count - 1))
                    ForEach(ticks.indices, id: \.self) { index in
                        let x = ticks.count == 1 ? width / 2 : inset + CGFloat(index) * interval
                        // Endpoint labels can use the control panel's 16-point padding.
                        let room = 2 * (min(x, width - x) + 16)
                        Text(ticks[index])
                            .multilineTextAlignment(.center)
                            .lineLimit(lines)
                            .minimumScaleFactor(0.8)
                            .frame(width: max(1, min(interval - 4, room)),
                                   height: geometry.size.height, alignment: .top)
                            .position(x: x, y: geometry.size.height / 2)
                    }
                }
            }
            .font(.caption2)
            .foregroundStyle(Theme.secondary)
            .accessibilityHidden(true)
    }
}

// MARK: - Compact parameter help

struct ParameterLabel: View {
    let title: String
    let explanation: String

    var body: some View {
        HStack(spacing: 5) {
            Text(title)
            ParameterHelp(title: title, explanation: explanation)
        }
    }
}

struct ParameterHelp: View {
    let title: String
    let explanation: String
    @State private var showing = false
    @State private var dismissal: Task<Void, Never>?

    var body: some View {
        Button { showing.toggle() } label: {
            Image(systemName: "info.circle")
                .font(.system(size: 11)).foregroundStyle(.secondary)
                .frame(width: 16, height: 18).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("About \(title)")
        .accessibilityHint(explanation)
        .onHover { inside in
            dismissal?.cancel()
            if inside { showing = true }
            else { dismissAfterPointerLeaves() }
        }
        .popover(isPresented: $showing, arrowEdge: .trailing) {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.headline)
                Text(explanation).font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(width: 260, alignment: .leading)
            .padding(14)
            .onHover { inside in
                dismissal?.cancel()
                if !inside { dismissAfterPointerLeaves() }
            }
        }
        .onDisappear { dismissal?.cancel() }
    }

    private func dismissAfterPointerLeaves() {
        // Allow the pointer to cross from the icon into its explanation.
        dismissal = Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(250))
            guard !Task.isCancelled else { return }
            showing = false
        }
    }
}

private struct ModelSetupView: View {
    @ObservedObject var setup: ModelSetup
    @State private var token = ""
    private let modelPage = URL(string: "https://huggingface.co/Metacreation/MIDI-GPT")!
    private let tokenPage = URL(string: "https://huggingface.co/settings/tokens")!

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Set Up Model").font(.title2.weight(.semibold))
            switch setup.phase {
            case .checking:
                ProgressView("Checking for the Expressive model…")
            case .downloading:
                if setup.verifying {
                    ProgressView("Verifying the Expressive model…")
                } else if let fraction = setup.fraction {
                    ProgressView("Downloading the Expressive model…", value: fraction)
                } else {
                    ProgressView("Connecting to Hugging Face…")
                }
                Button("Cancel Download") { setup.cancelDownload() }
            case .required:
                Text("Use an existing Expressive model file or download it from Hugging Face (359 MB).")
                    .foregroundStyle(Theme.secondary)
                if let message = setup.message {
                    Text(message).foregroundStyle(Theme.text).fixedSize(horizontal: false, vertical: true)
                }
                if setup.needsToken {
                    HStack(spacing: 16) {
                        Link("Open Model Page", destination: modelPage)
                        Link("Create Read Token", destination: tokenPage)
                    }
                    SecureField("Hugging Face read token", text: $token)
                        .textFieldStyle(.roundedBorder)
                }
                HStack(spacing: 12) {
                    Button("Download Model") {
                        setup.download(token: token)
                        token = ""
                    }
                    .buttonStyle(.borderedProminent)
                    Button("Locate Existing Model…") { setup.locate() }
                }
            case .available:
                EmptyView()
            }
        }
        .frame(width: 420, alignment: .leading)
        .padding(24)
        .glassSurface(radius: 18)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

// MARK: - Engine health badge (green ready / yellow busy / red unavailable)

struct StatusBadge: View {
    @ObservedObject var model: AppModel
    @ObservedObject var setup: ModelSetup

    private enum Health { case ready, busy, unavailable }

    private var health: Health {
        if model.engineReady && !model.generating && !model.importing { return .ready }
        if model.generating || model.importing || model.engineStarting || setup.phase != .available { return .busy }
        return .unavailable
    }

    private var label: String {
        switch health {
        case .ready: return "Ready to generate"
        case .busy:
            if model.generating { return "Generating, not ready yet" }
            if model.importing { return "Reading MIDI, not ready yet" }
            if setup.phase != .available { return "Model setup" }
            return "Starting, not ready yet"
        case .unavailable:
            return "Engine stopped"
        }
    }

    private var detail: String {
        switch health {
        case .ready: return model.asset == nil ? "Import MIDI to begin" : "Expressive model · On this Mac"
        case .busy:
            if model.generating {
                return model.cancelling ? "Cancelling · finished takes are kept" : "Take \(model.generationIndex) of \(model.generationTotal)…"
            }
            if model.importing { return "The original file stays unchanged" }
            if setup.phase == .required { return "Expressive model required" }
            if setup.phase == .checking { return "Checking for the model…" }
            if setup.phase == .downloading { return "Downloading the model…" }
            return "Loading the expressive model…"
        case .unavailable: return "Restart the engine to continue"
        }
    }

    private var dot: Color {
        switch health {
        case .ready: return .adaptive(0x2E9E55, 0x34C462)
        case .busy: return .adaptive(0xE3A400, 0xF2B71F)
        case .unavailable: return .adaptive(0xD33A2F, 0xEF5547)
        }
    }

    private var background: Color {
        switch health {
        case .ready: return .adaptive(NSColor(hex: 0xF1E8DC), NSColor(hex: 0xE2C49A, alpha: 0.10))
        case .busy: return .adaptive(NSColor(hex: 0xF1E8DC), NSColor(hex: 0xF2B71F, alpha: 0.14))
        case .unavailable: return .adaptive(NSColor(hex: 0xF1E8DC), NSColor(hex: 0xEF5547, alpha: 0.15))
        }
    }

    private var border: Color {
        switch health {
        case .ready: return .adaptive(NSColor(hex: 0xD3C1AA), NSColor(hex: 0xE2C49A, alpha: 0.38))
        case .busy: return .adaptive(NSColor(hex: 0xD3C1AA), NSColor(hex: 0xF2B71F, alpha: 0.5))
        case .unavailable: return .adaptive(NSColor(hex: 0xD3C1AA), NSColor(hex: 0xEF5547, alpha: 0.5))
        }
    }

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)
        HStack(spacing: 10) {
            Circle().fill(dot).frame(width: 12, height: 12)
                .overlay(Circle().stroke(dot.opacity(0.25), lineWidth: 3).padding(-3))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                Text(label).font(.system(size: 13, weight: .bold))
                Text(detail).font(.caption)
            }
            .foregroundStyle(Color.adaptive(0x3E2C20, 0xF1EBE2))
            Spacer(minLength: 0)
            if health == .unavailable {
                Button("Restart") { model.restart() }.controlSize(.small)
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(background, in: shape)
        .overlay(shape.strokeBorder(border, lineWidth: 2))
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.updatesFrequently)
    }
}
