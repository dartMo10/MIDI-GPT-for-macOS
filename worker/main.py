"""Private desktop file adapter around the unmodified MIDI-GPT HTTP service."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import logging
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import uuid
import weakref
from pathlib import Path
from typing import Literal

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("MIDIGPT_FAILED_REQUESTS_LOG", os.devnull)

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from midi_adapter import (MidiAsset, MidiInputError, audition_bytes, generation_payload,
                          melody_bytes, parse_midi, preserve_remix_reference, reference_melody, safe_stem)
from chord_adapter import (Key, Triad, candidate_slots, complete_slot, detect_key, export_chords,
                           make_payload, matches, plan_chords, reference_info, strong_beats)


class PrepareBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: str
    track_id: int
    instrument: int = 0
    temperature: float = Field(default=1, ge=.6, le=1.4, allow_inf_nan=False)
    max_notes: int = Field(default=8, ge=1, le=32)
    silence: int = Field(default=3, ge=0, le=9)
    seed: int = Field(default=-1, ge=-1, le=2**31 - 1)
    seed_mode: Literal["random", "fixed"] = "random"
    base_seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    source_take_id: str | None = None
    round: int = Field(default=1, ge=1)
    take_index: int = Field(default=1, ge=1, le=4)
    strategy: Literal["chain", "fan"] = "chain"
    amount: float = Field(default=.1, ge=.1, le=1, allow_inf_nan=False)
    mode: Literal["pitch", "full"] = "pitch"
    melody: Literal["single", "light", "poly"] = "single"
    creation: Literal["melody", "chords"] = "melody"
    key: str = "auto"
    chords_per_bar: Literal[1, 2] = 1
    ending: Literal["resolve", "open"] = "resolve"
    complexity: Literal["simple", "moderate", "colorful"] = "simple"
    style: Literal["sustained", "rhythmic"] = "sustained"
    voicing: int = Field(default=3, ge=3, le=5)
    vary_chords: bool = False
    batch_id: str | None = None


class AuditionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: str
    track_id: int
    take_id: str | None = None
    original_instrument: int | None = Field(default=None, ge=0, le=127)
    takes_instrument: int | None = Field(default=None, ge=0, le=127)


class FinishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    response: dict


class PromoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: str
    take_id: str


class AssetStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.assets: dict[str, MidiAsset] = {}
        self.jobs: dict[str, dict] = {}
        self.auditions = tempfile.TemporaryDirectory(prefix="midigpt-audition-")
        self._audition_cleanup = weakref.finalize(self, self.auditions.cleanup)

    def add(self, data: bytes, filename: str, kind: str | None = None) -> dict:
        asset = parse_midi(data, filename)
        summary = asset.summary()
        summary.update(reference_info(asset, kind))
        folder = self.root / asset.id
        folder.mkdir(mode=0o700)
        original = folder / "Original.mid"
        original.write_bytes(data)
        original.chmod(0o400)
        (folder / "source.json").write_text(json.dumps(summary, indent=2))
        self.assets[asset.id] = asset
        return summary

    def asset(self, asset_id: str) -> MidiAsset:
        try:
            asset = self.assets[asset_id]
        except KeyError as exc:
            raise MidiInputError("The imported MIDI is no longer available. Import it again.") from exc
        original = self.root / asset.id / "Original.mid"
        if hashlib.sha256(original.read_bytes()).hexdigest() != asset.sha256:
            raise MidiInputError("The retained original MIDI has changed. Import the source again.")
        return asset

    def prepare(self, body: PrepareBody) -> dict:
        if len(self.jobs) >= 200:
            raise MidiInputError("This session has reached 200 requests. Restart the app before generating more.")
        asset = self.asset(body.asset_id)
        job_id = uuid.uuid4().hex
        request_id = uuid.uuid4().hex
        settings = body.model_dump()
        source = None
        if body.source_take_id:
            source_job = self.jobs.get(body.source_take_id)
            if not source_job or not source_job["finished"] or source_job["asset_id"] != asset.id:
                raise MidiInputError("Select a completed take from the current Reference.")
            source = source_job["finished"]
            if source["settings"]["creation"] != body.creation:
                raise MidiInputError("Select a completed take from the current creation mode.")
            # First-take controls belong to the source. Only iteration controls
            # change during remix; changing the left panel cannot retag a take.
            for key in ("track_id", "instrument", "temperature", "max_notes", "silence", "melody", "key",
                        "chords_per_bar", "ending", "complexity", "style", "voicing"):
                settings[key] = source["settings"][key]
        if body.seed_mode == "fixed":
            if body.base_seed is None:
                raise MidiInputError("Enter a fixed seed number, or choose Random.")
            # Four slots per round keep prefixes stable when Takes changes.
            # The seed sequence is reproducible but Fan takes do not all reuse
            # the same source + settings + seed.
            settings["seed"] = (body.base_seed + ((body.round - 1) * 4) + body.take_index - 1) % 2**31
        elif body.seed == -1:
            settings["seed"] = secrets.randbelow(2**31)
        job = {"asset_id": asset.id, "request_id": request_id, "settings": settings,
               "finished": None, "source_name": source["name"] if source else None}
        if body.creation == "chords":
            payload = self.prepare_chords(asset, job, source)
            self.jobs[job_id] = job
            return {"job_id": job_id, "payload": payload}
        payload = generation_payload(asset, settings["track_id"], settings["instrument"],
                                     settings["temperature"], settings["max_notes"], settings["silence"],
                                     request_id, settings["seed"], settings["melody"])
        conditioning = payload["request"]["tracks"][1].get("bar_attributes")
        settings["melody_polyphony_conditioning"] = dict(conditioning[0]) if conditioning else None
        if source:
            source_data = self.take_bytes(source)
            ppq, melody = reference_melody(source_data, asset.bars, settings["instrument"])
            for bar in payload["score"]["tracks"][0]["bars"]:
                for note in bar["notes"]:
                    for key in ("onset_ticks", "duration_ticks"):
                        note[key] = round(note[key] * ppq / asset.ppq)
            payload["score"]["resolution"] = ppq
            payload["score"]["tracks"][1] = melody
            target = payload["request"]["tracks"][1]
            target["autoregressive"] = False
            target.pop("attributes", None)
            target["controls"] = {"remix": {"amount": body.amount, "mode": body.mode}}
        self.jobs[job_id] = job
        return {"job_id": job_id, "payload": payload}

    @staticmethod
    def take_bytes(record):
        data = Path(record["file_path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != record["midi_sha256"]:
            raise MidiInputError("The selected take has changed on disk. Select another take.")
        return data

    def prepare_chords(self, asset, job, source):
        settings = job["settings"]
        if settings["track_id"] not in range(len(asset.tracks)):
            raise MidiInputError("Select a Reference track.")
        track = asset.tracks[settings["track_id"]]
        supported_keys = [Key(root, minor) for root in range(12) for minor in (False, True)]
        keys = {key.name: key for key in supported_keys}
        key = detect_key(track) if settings["key"] == "auto" else keys.get(settings["key"])
        if key is None:
            raise MidiInputError("Choose Auto or a supported major or minor key.")
        settings["resolved_key"] = key.name
        weights = strong_beats(asset, track, settings["chords_per_bar"])
        previous = [Triad(*chord) for chord in source["chord_plan"]] if source else None
        batch = settings["batch_id"]
        prior = {tuple(Triad(*chord) for chord in other["finished"]["chord_plan"])
                 for other in self.jobs.values() if batch and other["asset_id"] == asset.id
                 and other["settings"]["batch_id"] == batch and other["finished"]
                 and other["settings"]["creation"] == "chords"}
        plan = plan_chords(key, settings, weights, previous, prior)
        payload, source_slots = make_payload(asset, settings, job["request_id"], plan,
                                             self.take_bytes(source) if source else None)
        job.update(plan=plan, key=key, source_slots=source_slots, payload=payload)
        return payload

    def finish_chords(self, job_id, job, asset, result):
        settings, plan = job["settings"], job["plan"]
        retry = job.get("retry")
        expected = retry[2] if retry is not None else list(range(len(plan)))
        if result.get("generated_bars", {}).get("1") != expected:
            raise MidiInputError("The engine did not complete the requested chord slots.")
        slots = [[] for _ in plan]
        seed = settings["seed"]
        if not (result.get("error") or result.get("truncated") or result.get("tokens", {}).get("truncated")):
            try:
                slots = candidate_slots(result["score"], asset, settings, job["source_slots"])
                seed = result.get("seed", seed)
            except (KeyError, IndexError, TypeError, ValueError, OverflowError):
                # Empty slots follow the same retry and repair path as missing triads.
                pass
        missing = [index for index, chord in enumerate(plan) if not matches(slots[index], chord)]
        if retry is None and missing:
            payload = copy.deepcopy(job["payload"])
            payload["request_id"] = uuid.uuid4().hex
            payload["request"]["config"]["seed"] = (settings["seed"] + 104729) % 2**31
            target = payload["request"]["tracks"][1]
            target["bars"] = missing
            for field in ("bar_attributes", "bar_controls"):
                target[field] = {index: target[field][index] for index in missing}
            # Condition the retry on the already accepted slots. Remix targets
            # retain the original onset schedule in the prepared payload.
            bars = payload["score"]["tracks"][1]["bars"]
            for index in set(range(len(plan))) - set(missing):
                bars[index]["notes"] = slots[index]
            job.update(request_id=payload["request_id"], retry=(slots, seed, missing))
            return {"retry_payload": payload}
        if retry is not None:
            original, seed, retried = retry
            slots = [notes if index in retried else original[index] for index, notes in enumerate(slots)]
        repaired = []
        span = asset.ppq * 4 // settings["chords_per_bar"]
        for index, chord in enumerate(plan):
            if not matches(slots[index], chord):
                source = job["source_slots"][index]["notes"] if job["source_slots"] else None
                slots[index] = complete_slot(slots[index], chord, settings, span, index, source)
                repaired.append(index)
        actual = {triad.tones: triad for root in range(12)
                  for minor in (False, True) for triad in (Triad(root, minor),)}
        if any(not matches(notes, chord) for notes, chord in zip(slots, plan)):
            raise MidiInputError("The chord take could not retain all of its triads and onsets. Try another take.")
        names = [actual[frozenset(note["pitch"] % 12 for note in notes)].name(job["key"]) for notes in slots]
        data, stats = export_chords(asset, slots, settings)
        details = {"chord_names": names, "chord_plan": [[chord.root, chord.minor] for chord in plan],
                   "repaired_chord_slots": repaired}
        return self.save_take(job_id, job, asset, data, stats, seed, result.get("timing", {}), details)

    def finish(self, body: FinishBody) -> dict:
        if body.job_id not in self.jobs:
            raise MidiInputError("This generation request is no longer available.")
        job = self.jobs[body.job_id]
        if job["finished"] is not None:
            return job["finished"]
        result = body.response
        if result.get("request_id") != job["request_id"]:
            raise MidiInputError("The engine response belongs to a different generation request.")
        if result.get("status") != "completed":
            raise MidiInputError("Generation did not complete. No partial take was accepted.")
        if result.get("dropped_context"):
            raise MidiInputError("The engine omitted Reference context. This take was not accepted.")
        asset = self.asset(job["asset_id"])
        if job["settings"]["creation"] == "chords":
            return self.finish_chords(body.job_id, job, asset, result)
        if result.get("tokens", {}).get("truncated"):
            raise MidiInputError("The melody exceeded the model context. Try fewer Max notes per bar.")
        expected = list(range(asset.bars))
        if result.get("generated_bars", {}).get("1") != expected:
            raise MidiInputError("The engine did not generate the complete requested melody part.")
        settings = job["settings"]
        score = result.get("score") or {}
        if settings["source_take_id"]:
            source = self.jobs[settings["source_take_id"]]["finished"]
            reference = Path(source["file_path"]).read_bytes()
            if hashlib.sha256(reference).hexdigest() != source["midi_sha256"]:
                raise MidiInputError("The reference take changed while remixing. No take was accepted.")
            score = preserve_remix_reference(score, reference, asset.bars, settings["instrument"], settings["mode"])
        # A remix already carries the accepted source take's lifted velocities.
        data, stats = melody_bytes(
            asset, score, settings["instrument"], settings["max_notes"],
            lift_velocity=not settings["source_take_id"], single_line=settings["melody"] == "single",
        )
        return self.save_take(body.job_id, job, asset, data, stats, result.get("seed"), result.get("timing", {}))

    def save_take(self, job_id, job, asset, data, stats, seed, timing, details=None):
        settings = job["settings"]
        name = f"{safe_stem(asset.filename)}_{settings['creation'].title()}_{job_id[:8]}.mid"
        path = self.root / asset.id / name
        path.write_bytes(data)
        record = {"id": job_id, "file_path": str(path.resolve()), "filename": name,
                  "seed": seed, "settings": settings, "source_sha256": asset.sha256,
                  "name": f"{settings['round']}{chr(64 + settings['take_index'])}",
                  "source_take_id": settings["source_take_id"], "source_name": job["source_name"],
                  "mode": settings["mode"] if settings["source_take_id"] else None,
                  "amount": settings["amount"] if settings["source_take_id"] else None,
                  "midi_sha256": hashlib.sha256(data).hexdigest(),
                  "stats": stats, "timing": timing, "creation": settings["creation"],
                  "model": "expressive_medium", "engine_version": "0.4.2"}
        if details:
            record.update(details)
        path.with_suffix(".json").write_text(json.dumps(record, indent=2))
        job["finished"] = record
        return record

    def promote(self, body: PromoteBody) -> dict:
        job = self.jobs.get(body.take_id)
        if not job or not job["finished"] or job["asset_id"] != body.asset_id:
            raise MidiInputError("Select a completed take from the current Reference.")
        record = job["finished"]
        kind = record["settings"]["creation"]
        return self.add(self.take_bytes(record), f"Take {record['name']}_{kind.title()}.mid", kind)

    def audition(self, body: AuditionBody) -> dict:
        asset = self.asset(body.asset_id)
        melody = None
        track_id = body.track_id
        if body.take_id:
            job = self.jobs.get(body.take_id)
            if not job or not job["finished"] or job["asset_id"] != asset.id:
                raise MidiInputError("Select a completed take from the current Reference.")
            record = job["finished"]
            melody = self.take_bytes(record)
            track_id = record["settings"]["track_id"]
        # One cached temporary MIDI per row/context; cleaned up with the worker.
        key = (f"{asset.id}-{track_id}-{body.take_id or 'original'}"
               f"-o{body.original_instrument}-t{body.takes_instrument}")
        path = Path(self.auditions.name) / f"{key}.mid"
        if not path.exists():
            path.write_bytes(audition_bytes(asset, track_id, melody,
                original_instrument=body.original_instrument, takes_instrument=body.takes_instrument))
        return {"file_path": str(path), "track_id": track_id,
                "duration": asset.bars * 4 * asset.tempo / 1_000_000}


def create_app(engine, token: str, root: Path):
    from midigpt.http.server import HttpServer, ModelEntry

    store = AssetStore(root)
    upstream = HttpServer({"expressive_medium": ModelEntry(id="expressive_medium", engine=engine,
                           label="expressive_medium", max_parallel=1)},
                          default_model="expressive_medium", max_queue=2,
                          max_generation_seconds=600)
    app = upstream.app
    app.state.desktop_store = store

    @app.middleware("http")
    async def private_session(request: Request, call_next):
        if request.headers.get("origin") or not secrets.compare_digest(
                request.headers.get("x-midigpt-token", ""), token):
            return JSONResponse(status_code=401, content={"detail": "Private desktop session required."})
        return await call_next(request)

    @app.exception_handler(MidiInputError)
    async def invalid_midi(_request, exc):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(OSError)
    async def storage_error(_request, _exc):
        return JSONResponse(status_code=507, content={"detail": "The app could not write its session files. Check disk space and folder permissions."})

    @app.post("/app/import")
    async def import_midi(request: Request, filename: str = "Chords.mid"):
        return store.add(await request.body(), filename)

    @app.post("/app/prepare")
    def prepare(body: PrepareBody):
        return store.prepare(body)

    @app.post("/app/finish")
    def finish(body: FinishBody):
        return store.finish(body)

    @app.post("/app/audition")
    def audition(body: AuditionBody):
        return store.audition(body)

    @app.post("/app/promote")
    def promote(body: PromoteBody):
        return store.promote(body)

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--data-root")
    parser.add_argument("--model-setup", choices=("check", "file", "download"))
    parser.add_argument("--parent-pid", type=int)
    args = parser.parse_args()
    if args.parent_pid:
        def parent_watchdog():
            while True:
                time.sleep(2)
                try:
                    os.kill(args.parent_pid, 0)
                except ProcessLookupError:
                    os._exit(0)
        threading.Thread(target=parent_watchdog, daemon=True).start()
    if args.model_setup:
        from model_setup import report, setup_model

        try:
            setup_model(args.model_setup, args.model)
        except Exception:
            report("setup_error", message="Model setup could not finish. Check the cache or choose an existing model file.")
        return
    if not args.model or not args.data_root:
        parser.error("--model and --data-root are required to start the engine")
    token = os.environ.get("MIDIGPT_APP_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("A private app session token is required.")
    # Hugging Face snapshots use a named symlink to an extensionless blob.
    # The engine uses the suffix to select the SafeTensors loader.
    model = Path(args.model).absolute()
    if not model.is_file() or model.suffix != ".safetensors":
        raise SystemExit("Choose the expressive_medium SafeTensors checkpoint.")
    # Inspect metadata before loading. Other models do not implement this UI's
    # expression/silence contract and must not be accepted under the same label.
    from safetensors import safe_open
    with safe_open(str(model), framework="pt") as weights:
        metadata = weights.metadata()
        config = json.loads(metadata.get("encoder_config", "{}"))
    architecture = json.loads(metadata.get("config", "{}"))
    if not (architecture.get("n_embd") == 768 and architecture.get("n_layer") == 12
            and config.get("emit_delta_tokens") and config.get("switchable_velocity")
            and config.get("switchable_microtiming") and config.get("num_bars_map") == [4, 8, 12, 16]):
        raise SystemExit("This prototype requires the expressive_medium checkpoint.")
    import torch
    import uvicorn
    from chord_engine import DesktopEngine

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    engine = DesktopEngine.from_checkpoint(str(model), device="cpu")
    app = create_app(engine, token, Path(args.data_root).resolve())
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                          log_level="warning", access_log=False,
                                          loop="asyncio", http="h11"))
    print(json.dumps({"event": "ready", "port": port, "engine_version": "0.4.2",
                      "model": "expressive_medium", "device": "cpu"}), flush=True)
    server.run(sockets=[sock])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"event": "error", "message": str(exc)}), flush=True)
        logging.exception("Worker startup failed")
        sys.exit(1)
