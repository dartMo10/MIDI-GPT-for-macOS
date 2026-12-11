"""Developer setup: copy an explicitly chosen known-good env; never edit it."""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--source-env", type=Path, required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
build = root / ".build"
target = build / "worker-env"
if target.exists():
    raise SystemExit("The isolated worker environment already exists. Reuse it; do not overwrite it implicitly.")
source = args.source_env.resolve() / "lib/python3.13/site-packages"
if not source.is_dir() or sys.version_info[:2] != (3, 13):
    raise SystemExit("This baseline requires Python 3.13 and a matching source environment.")
snapshot = {}
for p in source.rglob("*"):
    if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
        snapshot[str(p.relative_to(source))] = {"size": p.stat().st_size, "mtime_ns": p.stat().st_mtime_ns}
build.mkdir(exist_ok=True)
(build / "source-environment-baseline.json").write_text(json.dumps(snapshot))
subprocess.run([sys.executable, "-m", "venv", str(target)], check=True)
subprocess.run(["rsync", "-a", "--exclude", "__pycache__", "--exclude", "*.pyc",
                str(source) + "/", str(target / "lib/python3.13/site-packages") + "/"], check=True)
python = target / "bin/python"
subprocess.run([str(python), "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check",
                "-r", str(root / "requirements-build.txt")], check=True)
print("Prepared the isolated project runtime. The selected source environment was only read.")
