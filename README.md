# MIDI GPT for macOS

A macOS composer's aid that uses Metacreation Lab's MIDI-GPT to generate editable MIDI melodies from chord progressions and chord progressions from melodies. Composers select and develop the ideas in their own music.

**[Download the latest Mac app](https://github.com/dartMo10/MIDI-GPT-for-macOS/releases/latest)** · [All releases](RELEASES.md)

## Acknowledgements

This app depends on the MIDI-GPT model and code developed by Metacreation Lab for Creative AI at Simon Fraser University. Thank you to Philippe Pasquier and the MIDI-GPT team for creating and sharing the foundational work that makes this project possible. Explore [MIDI-GPT on GitHub](https://github.com/Metacreation-Lab/MIDI-GPT) and [the model and its terms](https://huggingface.co/Metacreation/MIDI-GPT).

## Download and requirements

Download v0.2.1 from [Releases](https://github.com/dartMo10/MIDI-GPT-for-macOS/releases). The app has been tested on Apple Silicon. It targets macOS 14 or later. A separate Mac and the minimum macOS version have not been verified.

The app has a local ad-hoc signature and is not notarized. macOS may block it when opened. See Apple's instructions for opening an app from an unidentified developer in Privacy & Security.

## Set up the MIDI-GPT model

The Expressive model is installed separately. It is not included in the app or repository.

1. Visit [Metacreation's MIDI-GPT model page](https://huggingface.co/Metacreation/MIDI-GPT), review its access conditions, and accept them if appropriate.
2. Open the app. If the model is missing, choose **Locate Existing Model** or **Download Model**. Downloading may require a Hugging Face read token.
3. Wait for **Ready to generate**. After setup, inference runs locally.

The model has separate terms from the app code. Metacreation's access page restricts model use to noncommercial research or education. Contact Metacreation Lab for clarification about other uses.

## Use

1. Import a MIDI reference containing four or eight complete 4/4 bars at a constant tempo.
2. Choose **Create Melody** or **Create Chords**, set the controls, and select **Generate**.
3. Audition the takes with the reference and select **Iterate** for variations.
4. Save or drag a take into Finder or a DAW. The exported MIDI contains the take.

The app uses a bundled Python worker and FluidR3 GM sound bank for auditioning. See [third-party notices](THIRD_PARTY_NOTICES.md).

## Build

The project uses Swift, Python 3.13, MIDI-GPT 0.4.2, PyInstaller, and Apple's Xcode command-line tools. The dependency snapshot is in `requirements.lock.txt`. The build script expects an isolated environment at `.build/worker-env`; `scripts/prepare_runtime.py` prepares it from an explicitly selected compatible environment.

Download `FluidR3_GM.sf2` from the [FluidR3 GM v3.1 release](https://github.com/pianobooster/fluid-soundfont/releases/tag/v3.1) into `Resources/SoundFonts/`. The build verifies its SHA-256. Run from the project root:

    .build/worker-env/bin/python scripts/build_app.py

The build produces `dist/MIDI GPT for macOS.app` with a local ad-hoc signature.

## License

The developer-owned app code is licensed under the [MIT License](LICENSE), copyright Dartmore Howell. MIDI-GPT, the Expressive model, and bundled dependencies have their own licenses and conditions. See [third-party notices](THIRD_PARTY_NOTICES.md).
