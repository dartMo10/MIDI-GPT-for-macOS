"""Find or fetch the exact checkpoint used by the desktop app."""

import hashlib
import json
import sys
from pathlib import Path

REPO = "Metacreation/MIDI-GPT"
FILENAME = "expressive_medium-final.safetensors"
REVISION = "9a21a3976ce4fbd78e607171c679d7b85f8b8625"
SHA256 = "8de3a5abd8813aa1b3d578985392b317daad593d2700d8135f7bd29703c62681"
SIZE = 358_750_104
HUB = "https://huggingface.co"


def report(event: str, **fields) -> None:
    print(json.dumps({"event": event, **fields}), flush=True)


def matches_checkpoint(path: Path) -> bool:
    try:
        if path.suffix != ".safetensors" or not path.is_file() or path.stat().st_size != SIZE:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == SHA256
    except OSError:
        return False


def setup_model(mode: str, selected: str | None) -> None:
    from huggingface_hub import get_token, hf_hub_download
    from huggingface_hub.errors import GatedRepoError, HfHubHTTPError, LocalEntryNotFoundError
    from tqdm import tqdm

    if selected:
        path = Path(selected)
        if matches_checkpoint(path):
            report("model_ready", path=str(path))
            return
    if mode == "file":
        report("setup_error", message=f"This file does not match the required {FILENAME} checkpoint.")
        return

    invalid_pinned_cache = False
    for revision in (REVISION, "main"):
        try:
            cached = Path(hf_hub_download(REPO, FILENAME, revision=revision, endpoint=HUB,
                                          local_files_only=True, token=False))
        except LocalEntryNotFoundError:
            continue
        if matches_checkpoint(cached):
            report("model_ready", path=str(cached))
            return
        if revision == REVISION:
            invalid_pinned_cache = True
    if mode == "check":
        report("model_missing")
        return

    # The app sends a one-time token on stdin. It never enters arguments or logs.
    token = sys.stdin.read(512).strip() or get_token()
    access_message = "Accept the model terms on Hugging Face, then enter a read token from that account."
    if not token:
        report("model_access", message=access_message)
        return

    class Progress(tqdm):
        def display(self, msg=None, pos=None):
            if self.total and not (self.desc or "").rstrip(": ").endswith("downloading bytes"):
                report("download_progress", fraction=min(1, self.n / self.total))

    try:
        path = Path(hf_hub_download(REPO, FILENAME, revision=REVISION, endpoint=HUB, token=token,
                                    force_download=invalid_pinned_cache, tqdm_class=Progress))
    except GatedRepoError:
        report("model_access", message=access_message)
        return
    except HfHubHTTPError as exc:
        if exc.response.status_code in (401, 403):
            report("model_access", message=access_message)
        else:
            report("setup_error", message="Hugging Face could not provide the required checkpoint. Try again later.")
        return
    except Exception as exc:
        # Some transports include request detail in exception strings. Keep setup output free of it.
        if isinstance(exc, OSError) and exc.errno in (13, 28):
            message = "The model could not be saved. Check free disk space and access to the Hugging Face cache."
        else:
            message = "The download did not finish. Check the connection and try again."
        report("setup_error", message=message)
        return

    report("model_verifying")
    if matches_checkpoint(path):
        report("model_ready", path=str(path))
    else:
        report("setup_error", message="The downloaded checkpoint did not pass verification. Try again.")
