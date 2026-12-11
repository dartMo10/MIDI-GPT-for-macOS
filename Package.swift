// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "MIDIGPTForMacOS",
    platforms: [.macOS(.v14)],
    products: [.executable(name: "MIDIGPTForMacOS", targets: ["MIDIGPTForMacOS"])],
    targets: [.executableTarget(name: "MIDIGPTForMacOS", path: "native")]
)
