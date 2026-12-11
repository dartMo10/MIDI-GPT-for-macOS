"""Build the private arm64 app and Python worker without model weights."""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import runpy
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"
PYTHON = BUILD / "worker-env/bin/python"
MODEL = runpy.run_path(str(ROOT / "worker/model_setup.py"))
APP = ROOT / "dist/MIDI GPT for macOS.app"
SOUNDFONT = ROOT / "Resources/SoundFonts/FluidR3_GM.sf2"
EXPECTED_SOUNDFONT_HASH = "74594e8f4250680adf590507a306655a299935343583256f3b722c48a1bc1cb0"


def run(*args, **kwargs):
    subprocess.run([str(a) for a in args], cwd=ROOT, check=True, **kwargs)


def build():
    if not PYTHON.exists():
        raise SystemExit("Prepare the isolated Python environment first. See docs/DEVELOPMENT.md.")
    if not SOUNDFONT.is_file() or hashlib.file_digest(SOUNDFONT.open("rb"), "sha256").hexdigest() != EXPECTED_SOUNDFONT_HASH:
        raise SystemExit("The pinned FluidR3 GM sound bank is missing or changed. See Resources/SoundFonts/SOURCE.md.")
    env = os.environ.copy()
    env.update({"PYINSTALLER_CONFIG_DIR": str(BUILD / "pyinstaller-cache"),
                "CLANG_MODULE_CACHE_PATH": str(BUILD / "clang-cache"),
                "SWIFTPM_MODULECACHE_OVERRIDE": str(BUILD / "swift-module-cache")})
    run(PYTHON, "-m", "PyInstaller", "--noconfirm", "--onedir", "--target-arch", "arm64",
        "--name", "midigpt-worker", "--distpath", BUILD / "frozen", "--workpath", BUILD / "pyinstaller",
        "--specpath", BUILD, "--paths", ROOT / "worker", "--collect-data", "midigpt",
        "--collect-data", "symusic", "--collect-submodules", "midigpt.inference",
        "--collect-submodules", "midigpt.attributes", "--hidden-import", "uvicorn.logging",
        "--hidden-import", "uvicorn.loops.asyncio", "--hidden-import", "uvicorn.protocols.http.h11_impl",
        "--hidden-import", "uvicorn.lifespan.on", "--exclude-module", "midigpt.training",
        "--exclude-module", "tkinter", "--exclude-module", "matplotlib", "--exclude-module", "IPython",
        "--exclude-module", "pytest", ROOT / "worker/main.py", env=env)
    run("xcrun", "swift", "build", "-c", "release", "--disable-sandbox", "--scratch-path", BUILD / "swift", env=env)
    binary_dir = subprocess.check_output(["xcrun", "swift", "build", "-c", "release", "--disable-sandbox",
                                          "--scratch-path", str(BUILD / "swift"), "--show-bin-path"], cwd=ROOT, env=env).decode().strip()
    # Xcode's Swift build engine may return its Products path. Both variants
    # are resolved by SwiftPM, rather than assuming an architecture subfolder.
    native = Path(binary_dir) / "MIDIGPTForMacOS"
    if not native.exists():
        native = BUILD / "swift/out/Products/Release/MIDIGPTForMacOS"
    staging = ROOT / "dist/MIDI GPT for macOS.staging.app"
    if staging.exists():
        shutil.rmtree(staging)
    contents = staging / "Contents"
    resources = contents / "Resources"
    (contents / "MacOS").mkdir(parents=True)
    resources.mkdir()
    shutil.copy2(native, contents / "MacOS/MIDIGPTForMacOS")
    run("ditto", BUILD / "frozen/midigpt-worker", resources / "Worker")
    if any(resources.rglob("*.safetensors")):
        raise SystemExit("A checkpoint was found in the staged app. The model must be installed separately.")
    run(PYTHON, ROOT / "scripts/make_examples.py")
    shutil.copytree(ROOT / "Examples", resources / "Examples")
    shutil.copytree(ROOT / "Resources/SoundFonts", resources / "SoundFonts")
    notices = resources / "Notices"
    notices.mkdir()
    shutil.copy2(ROOT / "THIRD_PARTY_NOTICES.md", notices / "THIRD_PARTY_NOTICES.md")
    site = BUILD / "worker-env/lib/python3.13/site-packages"
    inventory = []
    for info in sorted(site.glob("*.dist-info")):
        metadata = info / "METADATA"
        if not metadata.exists():
            continue
        lines = metadata.read_text(errors="replace").splitlines()
        fields = {key: next((v.partition(":")[2].strip() for v in lines if v.startswith(key + ":")), "")
                  for key in ("Name", "Version", "License", "License-Expression")}
        inventory.append(fields)
        target = notices / info.name
        target.mkdir()
        shutil.copy2(metadata, target / "METADATA")
        for item in info.iterdir():
            if item.name.lower().startswith(("license", "copying", "notice")):
                if item.is_dir():
                    shutil.copytree(item, target / item.name)
                else:
                    shutil.copy2(item, target / item.name)
    (notices / "DEPENDENCIES.json").write_text(json.dumps(inventory, indent=2))
    (notices / "MODEL-NOTICE.txt").write_text(
        "MIDI GPT for macOS v0.2.1.\n"
        "MIDI-GPT code: MIT, Metacreation Lab, Simon Fraser University.\n"
        "Model weights have separate non-commercial/access terms.\n"
        "The app loads the model from a separate local file or downloads it from Hugging Face.\n"
        f"Official model: {MODEL['HUB']}/{MODEL['REPO']}\n"
        f"Baseline: {MODEL['FILENAME']}\n"
        f"Revision: {MODEL['REVISION']}\n"
        f"SHA-256: {MODEL['SHA256']}\n")
    plist = {
        "CFBundleName": "MIDI GPT for macOS", "CFBundleDisplayName": "MIDI GPT for macOS",
        "CFBundleIdentifier": "local.midigpt.macos", "CFBundleExecutable": "MIDIGPTForMacOS",
        "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "0.2.1", "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "14.0", "LSMultipleInstancesProhibited": True,
        "NSHighResolutionCapable": True, "NSPrincipalClass": "NSApplication",
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        "CFBundleDocumentTypes": [{"CFBundleTypeName": "MIDI file", "CFBundleTypeRole": "Viewer",
                                   "LSHandlerRank": "Alternate", "LSItemContentTypes": ["public.midi-audio"]}],
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
    # Local ad-hoc identity only. This is not Developer ID signing/notarization.
    run("codesign", "--force", "--sign", "-", staging)
    run("codesign", "--verify", "--deep", "--strict", staging)
    if APP.exists():
        shutil.rmtree(APP)
    staging.rename(APP)
    (ROOT / "dist/BUILD-MANIFEST.json").write_text(json.dumps({
        "app_version": "0.2.1", "engine": "midigpt 0.4.2", "architecture": "arm64",
        "model_bundled": False, "model_revision": MODEL["REVISION"], "model_sha256": MODEL["SHA256"],
        "dependencies": inventory,
        "soundfont_sha256": EXPECTED_SOUNDFONT_HASH,
        "signing": "local ad-hoc; not notarized", "public_distribution": True,
    }, indent=2))
    print(f"Built {APP}")


if __name__ == "__main__":
    build()
