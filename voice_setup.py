#!/usr/bin/env python3
"""voice_setup.py - set up the optional local voice typing engines.

    python3 voice_setup.py setup      create .venv-voice and install PyTorch + Transformers
    python3 voice_setup.py download   pre-download both model checkpoints (~6 GB)
    python3 voice_setup.py status     show whether the voice environment is installed

The board server stays standard-library only; the local speech models run in
``.venv-voice`` through ``voice_service.py``. Models are cached by
Hugging Face under ~/.cache/huggingface (or HF_HOME) and run offline after the
first download. Nothing extra is needed to use the board without voice typing.

Engines:
    granite  ibm-granite/granite-speech-5.0-470m-turboctc   (default, fast)
    cohere   CohereLabs/cohere-transcribe-2.0               (most accurate)
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV_DIR = HERE / ".venv-voice"
REQUIREMENTS = ('transformers[torch,audio]>=5.27.0',)
MODELS = {
    "granite": "ibm-granite/granite-speech-5.0-470m-turboctc",
    "cohere": "CohereLabs/cohere-transcribe-2.0",
}


def hf_cache_dir() -> Path:
    env = (os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or "").strip()
    if env:
        return Path(env).expanduser()
    hf_home = (os.environ.get("HF_HOME") or "").strip()
    base = Path(hf_home).expanduser() if hf_home else Path.home() / ".cache" / "huggingface"
    return base / "hub"


def model_cached(engine: str) -> bool:
    model = MODELS.get(engine)
    if not model:
        return False
    folder = hf_cache_dir() / ("models--" + model.replace("/", "--"))
    snapshots = folder / "snapshots"
    if not snapshots.is_dir():
        return False
    for snap in snapshots.iterdir():
        config = snap / "config.json"
        if not config.is_file():
            continue
        try:
            if config.stat().st_size <= 0:
                continue
        except OSError:
            continue
        weights = list(snap.glob("*.safetensors")) + list(snap.glob("*.bin")) + list(snap.glob("*.onnx"))
        for weight in weights:
            try:
                if weight.is_file() and weight.stat().st_size > 0:
                    return True
            except OSError:
                continue
    return False


def model_cache_dir(engine: str) -> Path | None:
    model = MODELS.get(engine)
    if not model:
        return None
    return hf_cache_dir() / ("models--" + model.replace("/", "--"))


def remove_model(engine: str) -> dict:
    """Delete the cached model checkpoint for an engine; keeps the shared venv."""
    folder = model_cache_dir(engine)
    if folder is None:
        return {"engine": engine, "removed": False, "freed_bytes": 0}
    freed = 0
    blobs = folder / "blobs"
    try:
        if blobs.is_dir():
            for entry in blobs.iterdir():
                try:
                    if entry.is_file():
                        freed += entry.stat().st_size
                except OSError:
                    pass
        existed = folder.exists()
        if existed:
            shutil.rmtree(folder)
    except OSError as exc:
        raise RuntimeError(f"could not remove {folder}: {exc}") from exc
    return {"engine": engine, "removed": bool(existed), "freed_bytes": freed}


def venv_python(root: Path = HERE) -> Path:
    target = root / ".venv-voice"
    if sys.platform.startswith("win"):
        return target / "Scripts" / "python.exe"
    return target / "bin" / "python"


def installed(root: Path = HERE) -> bool:
    python = venv_python(root)
    if not python.is_file():
        return False
    probe = subprocess.run(
        [str(python), "-c", "import torch, transformers"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return probe.returncode == 0


def ensure_venv(root: Path = HERE) -> Path:
    target = root / ".venv-voice"
    python = venv_python(root)
    if not python.is_file():
        print(f"voice_setup: creating {target} ...", flush=True)
        venv.EnvBuilder(with_pip=True, clear=False).create(str(target))
    return python


def pip_install(python: Path, args: list[str]) -> int:
    command = [str(python), "-m", "pip", "install", "--disable-pip-version-check", *args]
    print("voice_setup: " + " ".join(command), flush=True)
    return subprocess.run(command).returncode


def setup(root: Path = HERE) -> int:
    if shutil.which("nvidia-smi"):
        print("voice_setup: NVIDIA GPU detected", flush=True)
    python = ensure_venv(root)
    code = pip_install(python, ["--upgrade", "pip"])
    if code != 0:
        return code
    return pip_install(python, list(REQUIREMENTS))


def download(root: Path = HERE, engines: list[str] | None = None) -> int:
    python = venv_python(root)
    if not python.is_file():
        print("voice_setup: run 'python3 voice_setup.py setup' first", file=sys.stderr)
        return 1
    selected = engines or list(MODELS)
    script = (
        "import sys\n"
        "from huggingface_hub import snapshot_download\n"
        "for model in sys.argv[1:]:\n"
        "    print('downloading', model, flush=True)\n"
        "    snapshot_download(model)\n"
        "    print('ready', model, flush=True)\n"
    )
    command = [str(python), "-c", script, *[MODELS[name] for name in selected]]
    print("voice_setup: " + " ".join(command[:2]) + " ...", flush=True)
    return subprocess.run(command).returncode


def status(root: Path = HERE) -> int:
    python = venv_python(root)
    print(f"venv:      {root / '.venv-voice'} ({'present' if python.is_file() else 'missing'})")
    print(f"installed: {'yes' if installed(root) else 'no'}")
    if python.is_file():
        probe = subprocess.run([str(python), "-c", "import torch, transformers; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), 'transformers', transformers.__version__)"], capture_output=True, text=True)
        print((probe.stdout or probe.stderr).strip())
    try:
        from huggingface_hub import try_to_load_from_cache  # noqa: PLC0415
    except Exception:
        try_to_load_from_cache = None
    for name, model in MODELS.items():
        state = "cached" if model_cached(name) else "not downloaded"
        print(f"model {name}: {model} ({state})")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="set up agent-board local voice recognition")
    parser.add_argument(
        "command",
        nargs="?",
        default="setup",
        choices=("setup", "download", "status"),
        help="setup (default), download or status",
    )
    parser.add_argument(
        "engines",
        nargs="*",
        choices=tuple(MODELS),
        help="for download: which engines to pre-download (default: all)",
    )
    args = parser.parse_args(argv)
    if args.command == "setup":
        return setup()
    if args.command == "download":
        return download(engines=args.engines or None)
    return status()


if __name__ == "__main__":
    sys.exit(main())
