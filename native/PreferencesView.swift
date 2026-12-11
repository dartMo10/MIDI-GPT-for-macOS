import SwiftUI

struct PreferencesView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Form {
            Section("Playback Instruments") {
                instrumentPicker("Reference", selection: $model.originalPlaybackInstrument,
                    explanation: "Audition sound for the Reference, alone or accompanying a take.")
                instrumentPicker("All Takes", selection: $model.takesPlaybackInstrument,
                    explanation: "Audition sound for generated melodies and chords.")
            }
            Section("Generation Seed") {
                HStack {
                        ParameterLabel(title: "Seed", explanation: "Random uses new choices for each run. Fixed repeats a batch with the same number, Reference and settings.")
                    Picker("Seed", selection: $model.seedMode) {
                        Text("Random").tag("random")
                        Text("Fixed").tag("fixed")
                    }
                    .pickerStyle(.segmented).labelsHidden()
                }
                if model.seedMode == "fixed" {
                    HStack {
                        ParameterLabel(title: "Number", explanation: "Starting number for a repeatable batch. Enter a whole number from 0 to 2147483647.")
                        TextField("Number", text: $model.fixedSeedText)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .accessibilityLabel("Fixed seed number")
                    }
                    if model.fixedSeed == nil {
                        Text("Enter a whole number from 0 to 2147483647.")
                            .font(.caption).foregroundStyle(.red)
                    }
                }
            }
            .disabled(model.generating)
        }
        .formStyle(.grouped)
        .frame(width: 440)
        .fixedSize(horizontal: false, vertical: true)
        .padding(.vertical, 8)
        .navigationTitle("Preferences")
    }

    private func instrumentPicker(_ title: String, selection: Binding<Int>, explanation: String) -> some View {
        Picker(selection: selection) {
            ForEach(AppModel.instruments, id: \.0) { item in
                Text(item.1).tag(item.0)
            }
        } label: {
            ParameterLabel(title: title, explanation: explanation)
        }
    }
}
