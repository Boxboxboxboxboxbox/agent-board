#!/usr/bin/env python3
"""voice_install.py - install one local voice typing engine in the background.

    python3 voice_install.py <granite|cohere> <progress.json>

Creates ``.venv-voice`` when missing, installs PyTorch + Transformers, then
downloads the engine's model checkpoint through Hugging Face. Progress is
written to the JSON file as it goes so the Web UI can show a progress bar:

    {"engine": "granite", "phase": "env|deps|model|done|error",
     "percent": 0-100, "downloaded": bytes, "total": bytes,
     "message": "...", "error": "...", "updated": unix_time}

``percent`` is -1 while a step has no reliable total (installing packages).
The board server starts this script detached; do not run it while the engine
is already downloading.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import voice_setup

HERE = Path(__file__).resolve().parent

DOWNLOAD_SCRIPT = r"""
import json
import os
import sys
import threading
import time

model, out, engine = sys.argv[1], sys.argv[2], sys.argv[3]

from huggingface_hub import HfApi, snapshot_download
from huggingface_hub.constants import HF_HUB_CACHE

total = 0
try:
    info = HfApi().model_info(model, files_metadata=True)
    total = sum((getattr(item, "size", None) or 0) for item in (info.siblings or []))
except Exception:
    total = 0

cache_root = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or HF_HUB_CACHE
folder = os.path.join(cache_root, "models--" + model.replace("/", "--"))


def written():
    size = 0
    try:
        for root, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    size += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
    except OSError:
        pass
    return size


def write(payload):
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    os.replace(tmp, out)


stop = threading.Event()


def watch():
    while not stop.is_set():
        have = written()
        percent = int(max(0, min(99, (have / total * 100) if total else 0)))
        write(
            {
                "engine": engine,
                "phase": "model",
                "percent": percent,
                "downloaded": have,
                "total": total,
                "message": "Downloading model weights",
                "updated": time.time(),
            }
        )
        stop.wait(0.5)


thread = threading.Thread(target=watch, daemon=True)
thread.start()
try:
    snapshot_download(model)
finally:
    stop.set()
    thread.join(timeout=1)

have = written()
write(
    {
        "engine": engine,
        "phase": "done",
        "percent": 100,
        "downloaded": have,
        "total": total or have,
        "message": "Installed",
        "updated": time.time(),
    }
)
"""


def write_progress(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser_args = list(sys.argv[1:] if argv is None else argv)
    if len(parser_args) != 2:
        print("usage: voice_install.py <granite|cohere> <progress.json>", file=sys.stderr)
        return 2
    engine = parser_args[0].strip().lower()
    progress_path = Path(parser_args[1])
    if engine not in voice_setup.MODELS:
        write_progress(
            progress_path,
            {"engine": engine, "phase": "error", "percent": 0, "message": "Unknown engine", "error": f"unknown engine {engine!r}", "updated": time.time()},
        )
        return 2

    def report(phase: str, percent: int, message: str, extra: dict | None = None) -> None:
        payload = {"engine": engine, "phase": phase, "percent": percent, "message": message, "updated": time.time()}
        if extra:
            payload.update(extra)
        write_progress(progress_path, payload)

    try:
        if not voice_setup.installed():
            report("deps", -1, "Installing PyTorch and Transformers")
            setup = subprocess.run([sys.executable, str(HERE / "voice_setup.py"), "setup"])
            if setup.returncode != 0:
                report("error", 0, "Could not install the voice environment", {"error": f"voice_setup.py setup exited with code {setup.returncode}"})
                return 1
        report("model", 0, "Starting model download", {"downloaded": 0, "total": 0})
        model = voice_setup.MODELS[engine]
        download = subprocess.run([str(voice_setup.venv_python()), "-c", DOWNLOAD_SCRIPT, model, str(progress_path), engine])
        if download.returncode != 0:
            current = {}
            try:
                current = json.loads(progress_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
            if current.get("phase") != "done":
                report("error", 0, "Model download failed", {"error": f"download exited with code {download.returncode}"})
                return 1
        if not voice_setup.model_cached(engine):
            report("error", 0, "Model files are missing after download", {"error": "model not found in cache after download"})
            return 1
        report("done", 100, "Installed")
        return 0
    except Exception as exc:  # noqa: BLE001 - report any failure to the UI
        report("error", 0, "Install failed", {"error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
