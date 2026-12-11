"""Exercise the real Swift AppModel against the real adapter and synthetic inference.

No app test hooks, model loading, user sessions, playback or preferences writes.
Run with .build/worker-env/bin/python scripts/validate_generation_workflow.py.
"""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
from main import AssetStore, FinishBody, PrepareBody

DATA = ROOT / ".build/independent-generation-validation"
DATA.mkdir(exist_ok=True)
store = AssetStore(DATA)
requests = []
control = {"label": "", "fail_at": None}

SWIFT = r'''
// Test-only extension compiled beside the unmodified production AppModel.
extension AppModel {
    func configureWorkflowCheck(port: Int, root: URL) {
        self.port = port
        self.sessionRoot = root
        self.engineReady = true
    }
    func markWorkflowCheck(_ label: String, failAt: Int? = nil) async throws {
        var body: [String: Any] = ["label": label]
        if let failAt { body["fail_at"] = failAt }
        _ = try await api("/test/control", body: json(body))
    }
}

@main struct WorkflowCheck {
    @MainActor static func completed(_ model: AppModel) async throws {
        let end = Date().addingTimeInterval(15)
        while model.generating && Date() < end {
            try await Task.sleep(for: .milliseconds(10))
        }
        precondition(!model.generating, "Round did not finish")
    }

    @MainActor static func main() async throws {
        let args = CommandLine.arguments
        let model = AppModel.shared
        precondition(model.polyphonyLevel == 0, "Polyphony must default to 0")
        for (level, mode) in ["single", "light", "poly"].enumerated() {
            model.polyphonyLevel = Double(level)
            precondition(model.melodyMode == mode)
            for instrument in [42, 73, 11, 0] {
                model.influence = instrument
                precondition(model.melodyMode == mode && model.polyphonyLevel == Double(level), "Instrument changed the Polyphony setting")
            }
        }
        model.melodyMode = "single"
        model.configureWorkflowCheck(port: Int(args[1])!, root: URL(fileURLWithPath: args[2]))
        await model.importMIDI(URL(fileURLWithPath: args[3]))
        precondition(model.asset != nil && model.errorMessage == nil)
        model.generationCount = 4
        model.iterationStrategy = "chain"
        try await model.markWorkflowCheck("generate-chain")
        model.generate()
        try await completed(model)
        precondition(model.errorMessage == nil && model.takes.map(\.name) == ["1A", "1B", "1C", "1D"])
        precondition(model.takes.allSatisfy { $0.sourceName == nil && $0.sourceDescription == "Original chords" })
        let firstBatch = model.takes
        precondition(Set(firstBatch.compactMap(\.seed)).count == 4)

        model.selectedTakeID = firstBatch[1].id
        try await model.markWorkflowCheck("iterate-chain")
        model.iterate()
        try await completed(model)
        precondition(model.errorMessage == nil && model.takes.count == 8)
        precondition(Array(model.takes.suffix(4)).map(\.name) == ["2A", "2B", "2C", "2D"])
        precondition(Array(model.takes.suffix(4)).map(\.sourceName) == ["1B", "2A", "2B", "2C"])

        model.iterationStrategy = "fan"
        model.generationCount = 2
        model.selectedTakeID = firstBatch[0].id
        try await model.markWorkflowCheck("iterate-fan")
        model.iterate()
        try await completed(model)
        precondition(model.errorMessage == nil && model.takes.count == 10)
        precondition(Array(model.takes.suffix(2)).map(\.sourceName) == ["1A", "1A"])

        model.generationCount = 4
        try await model.markWorkflowCheck("generate-fan")
        model.generate()
        try await completed(model)
        precondition(model.errorMessage == nil && model.takes.count == 4)
        precondition(model.takes.allSatisfy { $0.sourceName == nil })
        let previousIDs = model.takes.map(\.id)
        if model.seedMode == "fixed" {
            precondition(model.takes.map(\.seed) == firstBatch.map(\.seed))
        }

        try await model.markWorkflowCheck("first-failure", failAt: 1)
        model.generate()
        try await completed(model)
        precondition(model.errorMessage != nil && model.takes.map(\.id) == previousIDs)

        try await model.markWorkflowCheck("partial-failure", failAt: 2)
        model.generate()
        try await completed(model)
        precondition(model.errorMessage != nil && model.takes.count == 1 && model.takes[0].name == "1A")
        let retained = model.takes[0].id

        try await model.markWorkflowCheck("cancel-after-first")
        model.generate()
        let end = Date().addingTimeInterval(15)
        while model.generating && model.generationIndex < 2 && Date() < end {
            try await Task.sleep(for: .milliseconds(1))
        }
        precondition(model.generating && model.generationIndex == 2)
        model.cancel()
        try await completed(model)
        precondition(model.takes.count == 1 && model.takes[0].id != retained)
        precondition(model.progress.contains("Cancelled"))
        print("PASSED native Generate, Chain/Fan Iterate, seed, failure and cancellation checks (\(model.seedMode))")
    }
}
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.loads(raw) if self.headers.get("Content-Type") == "application/json" else raw
        status = 200
        if self.path == "/test/control":
            control.update(label=body["label"], fail_at=body.get("fail_at"), count=0)
            response = {}
        elif self.path.startswith("/app/import?"):
            response = store.add(raw, "Synthetic_Chords.mid")
        elif self.path == "/app/prepare":
            control["count"] += 1
            if control.get("fail_at") == control["count"]:
                status, response = 500, {"detail": "Injected generation failure"}
            else:
                response = store.prepare(PrepareBody(**body))
                requests.append({"label": control["label"], "body": body, "payload": response["payload"]})
        elif self.path == "/generate":
            if control["label"] == "cancel-after-first" and control["count"] == 2:
                import time
                time.sleep(.3)
            score = copy.deepcopy(body["score"])
            for i, bar in enumerate(score["tracks"][1]["bars"]):
                if not bar["notes"]:
                    bar["notes"] = [{"pitch": 72 + i, "velocity": 80, "onset_ticks": 0,
                                     "duration_ticks": score["resolution"], "delta": 0}]
            response = {"request_id": body["request_id"], "status": "completed", "score": score,
                        "generated_bars": {"1": list(range(len(score["tracks"][1]["bars"])))},
                        "seed": body["request"]["config"]["seed"]}
        elif self.path == "/app/finish":
            response = store.finish(FinishBody(**body))
        elif self.path.endswith("/cancel"):
            response = {}
        else:
            status, response = 404, {"detail": self.path}
        data = json.dumps(response).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run():
    harness = DATA / "AppModelWorkflowCheck.swift"
    harness.write_text((ROOT / "native/AppModel.swift").read_text() + "\n" + SWIFT)
    binary = DATA / "workflow-check"
    subprocess.run(["xcrun", "swiftc", "-parse-as-library", "-module-cache-path",
                    str(ROOT / ".build/swift-module-cache"), str(harness),
                    str(ROOT / "native/MIDIRoll.swift"), str(ROOT / "native/MIDIPlayer.swift"),
                    str(ROOT / "native/ModelSetup.swift"),
                    "-o", str(binary)], check=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    source = ROOT / "Examples/Evening_Chords_4_Bars.mid"
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    try:
        for policy in ("random", "fixed"):
            requests.clear()
            subprocess.run([str(binary), str(server.server_port), str(DATA), str(source),
                            "-seedMode", policy, "-fixedSeed", "1234"], check=True, timeout=60)
            groups = {label: [r for r in requests if r["label"] == label]
                      for label in {r["label"] for r in requests}}
            for label in ("generate-chain", "generate-fan"):
                batch = groups[label]
                assert len(batch) == 4
                assert len({r["payload"]["request"]["config"]["seed"] for r in batch}) == 4
                for r in batch:
                    assert not r["body"].get("source_take_id")
                    target = r["payload"]["request"]["tracks"][1]
                    assert target["autoregressive"] and "remix" not in target.get("controls", {})
                    assert all(not bar["notes"] for bar in r["payload"]["score"]["tracks"][1]["bars"])
                    assert r["payload"]["score"]["tracks"][0]["bars"][0]["notes"]
            for label in ("iterate-chain", "iterate-fan"):
                for r in groups[label]:
                    assert r["body"]["source_take_id"]
                    assert not r["payload"]["request"]["tracks"][1]["autoregressive"]
                    assert r["payload"]["request"]["tracks"][1]["controls"]["remix"]
            assert len({r["body"]["source_take_id"] for r in groups["iterate-chain"]}) == 4
            assert len({r["body"]["source_take_id"] for r in groups["iterate-fan"]}) == 1
            assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
        (DATA / "report.json").write_text(json.dumps({"status": "passed", "inference": "synthetic",
            "native_app_model": "production source", "policies": ["random", "fixed"],
            "checks": ["four independent Generate requests under Chain and Fan", "Chain/Fan Iterate lineage",
                       "distinct and repeatable seeds", "failure retention", "cancellation retention",
                       "original source unchanged", "Polyphony defaults to 0; all three slider values survive instrument changes"]}, indent=2))
    finally:
        server.shutdown()
        store.auditions.cleanup()


if __name__ == "__main__":
    run()
