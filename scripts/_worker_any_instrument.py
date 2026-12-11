"""Test-only launcher: runs the normal worker but accepts any General MIDI instrument.
Used by scripts/instrument_chord_check.py. Does not change the app."""
import runpy, sys
from pathlib import Path
worker_dir = Path(__file__).resolve().parents[1] / "worker"
sys.path.insert(0, str(worker_dir))
import midi_adapter
midi_adapter.INSTRUMENTS = {n: f"GM {n}" for n in range(128)}
sys.argv[0] = str(worker_dir / "main.py")
runpy.run_path(str(worker_dir / "main.py"), run_name="__main__")
