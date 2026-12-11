"""Relocate the complete app and validate its worker with a clean environment."""
import argparse
import json
import os
import selectors
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--model", type=Path, default=root / ".build/models/expressive_medium-final.safetensors")
args = parser.parse_args()
app = root / "dist/MIDI GPT for macOS.app"
moved = root / ".build/Relocation Check" / uuid.uuid4().hex[:8] / "Moved Prototype.app"
moved.parent.mkdir(parents=True)
subprocess.run(["ditto", str(app), str(moved)], check=True)
assert not list(moved.rglob("*.safetensors")), "The app contains model weights"
token = uuid.uuid4().hex + uuid.uuid4().hex
env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "MIDIGPT_APP_TOKEN": token,
       "PYTHONNOUSERSITE": "1", "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
       "MIDIGPT_FAILED_REQUESTS_LOG": "/dev/null", "OMP_NUM_THREADS": "4"}
worker = moved / "Contents/Resources/Worker/midigpt-worker"
setup_env = {**env, "HF_HOME": str(moved.parent / "empty-hf-home")}


def setup(mode, *options, environment=setup_env):
    output = subprocess.check_output([str(worker), "--model-setup", mode, *options],
                                     env=environment, cwd=moved.parent, text=True, timeout=60)
    return json.loads(output.strip().splitlines()[-1])


assert setup("check")["event"] == "model_missing"
manual = setup("file", "--model", str(args.model.absolute()))
assert manual["event"] == "model_ready", manual
cached = setup("check", environment=env)
model = cached["path"] if cached["event"] == "model_ready" else manual["path"]
log_path = root / ".build/relocated-worker.log"
start = time.monotonic()
with log_path.open("w") as errors:
    child = subprocess.Popen([str(worker), "--model", str(model), "--data-root",
                              str(root / ".build/relocated-data"), "--parent-pid", str(os.getpid())],
                             cwd=moved.parent, env=env, stdout=subprocess.PIPE, stderr=errors)
    try:
        selector = selectors.DefaultSelector()
        selector.register(child.stdout, selectors.EVENT_READ)
        ready = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and child.poll() is None:
            if not selector.select(timeout=.2):
                continue
            line = child.stdout.readline()
            try:
                message = json.loads(line)
            except (ValueError, TypeError):
                continue
            if message.get("event") == "error":
                raise RuntimeError(message.get("message"))
            if message.get("event") == "ready":
                ready = message
                break
        assert ready, "Relocated worker did not start; see .build/relocated-worker.log"
        port = ready["port"]
        cold = round(time.monotonic() - start, 2)
        # Readiness is emitted just before Uvicorn begins accepting.
        for attempt in range(30):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2)
            except urllib.error.HTTPError as exc:
                assert exc.code == 401
                break
            except OSError:
                time.sleep(.1)
            else:
                raise AssertionError("Private service accepted a request without its session token")
        else:
            raise AssertionError("Service never became reachable")
        report = {"relocated_app": str(moved), "cold_worker_start_seconds": cold,
                  "model_bundled": False, "empty_offline_cache": "model_missing",
                  "selected_model_validated": True, "offline_cache_found": cached["event"] == "model_ready",
                  "clean_child_path": env["PATH"], "external_python_environment": False,
                  "unauthenticated_request_rejected": True, "workflows": []}
        for bars, instrument, count in [(4, 42, 1), (8, 0, 4)]:
            command = [sys.executable, str(root / "scripts/smoke_workflow.py"), "--port", str(port),
                       "--bars", str(bars), "--instrument", str(instrument), "--count", str(count),
                       "--max-notes", "6", "--silence", "3"]
            if bars == 4:
                command.append("--round-trip-chords")
            result = subprocess.run(command, cwd=root, env={**os.environ, "MIDIGPT_APP_TOKEN": token,
                                                           "PYTHONDONTWRITEBYTECODE": "1"},
                                    capture_output=True, text=True, timeout=180, check=True)
            records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
            assert len(records) == count + (bars == 4)
            report["workflows"].extend(records)
            print(result.stdout, end="", flush=True)
        (root / ".build/bundle-validation.json").write_text(json.dumps(report, indent=2))
        print(json.dumps({k: v for k, v in report.items() if k != "workflows"}), flush=True)
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
