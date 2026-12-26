#!/usr/bin/env python3
"""voice_service.py - optional local speech-to-text sidecar for agent-board.

Runs in its own virtualenv (``.venv-voice``, created by ``voice_setup.py``) so
the board server itself stays standard-library only. The Web UI talks to this
process through the board server's ``/api/voice/*`` routes; audio never leaves
the machine.

Engines (both Apache-2.0, open weights, loaded lazily on first use):

    granite  ibm-granite/granite-speech-5.0-470m-turboctc
             470M FastConformer CTC, fast, 7 languages (default)
    cohere   CohereLabs/cohere-transcribe-2.0
             2B FastConformer encoder-decoder, most accurate, 14 languages

HTTP API (localhost only):

    GET  /health                          service and engine state
    POST /warm          {"engine": id}    load an engine now
    POST /transcribe?engine=id            WAV or raw 16 kHz mono s16le PCM body
                                          -> {"ok": true, "text": "...", ...}

    python voice_service.py [--host 127.0.0.1] [--port 8791]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import threading
import time
import traceback
import wave
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("AGENT_BOARD_VOICE_PORT") or 8791)
MAX_BODY = 16 * 1024 * 1024
TARGET_RATE = 16000

ENGINES = {
    "granite": {
        "id": "granite",
        "label": "Granite Speech 5.0 TurboCTC",
        "description": "Fast 470M local model, 7 languages. Default.",
        "model": "ibm-granite/granite-speech-5.0-470m-turboctc",
        "license": "Apache-2.0",
    },
    "cohere": {
        "id": "cohere",
        "label": "Cohere Transcribe 2",
        "description": "Most accurate open-weight model, 2B, 14 languages.",
        "model": "CohereLabs/cohere-transcribe-2.0",
        "license": "Apache-2.0",
    },
}
DEFAULT_ENGINE = "granite"

_LOCK = threading.Lock()
_STATE = {
    "engine": None,
    "loading": None,
    "error": None,
    "device": None,
    "loaded_at": None,
}
_MODELS: dict[str, dict] = {}


def engine_ids() -> list[str]:
    return list(ENGINES)


def _import_ml():
    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415
    import transformers  # noqa: PLC0415

    return np, torch, transformers


def _unload_locked():
    if not _MODELS:
        return
    _MODELS.clear()
    _STATE["engine"] = None
    _STATE["loaded_at"] = None
    try:
        import gc  # noqa: PLC0415

        gc.collect()
        import torch  # noqa: PLC0415

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _load_locked(engine_id: str) -> dict:
    if engine_id not in ENGINES:
        raise ValueError(f"unknown voice engine {engine_id!r}; use one of {', '.join(ENGINES)}")
    if _STATE["engine"] == engine_id and engine_id in _MODELS:
        return _MODELS[engine_id]
    np, torch, transformers = _import_ml()
    del np
    _unload_locked()
    _STATE["loading"] = engine_id
    _STATE["error"] = None
    try:
        spec = ENGINES[engine_id]
        model_id = spec["model"]
        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        if engine_id == "granite":
            processor = transformers.AutoProcessor.from_pretrained(model_id)
            model = transformers.AutoModelForCTC.from_pretrained(model_id, dtype=dtype)
            model.to(device)
            model.eval()
            entry = {"processor": processor, "model": model, "kind": "ctc"}
        elif engine_id == "cohere":
            processor = transformers.AutoProcessor.from_pretrained(model_id)
            model = transformers.AutoModelForSpeechSeq2Seq.from_pretrained(model_id, dtype=dtype)
            model.to(device)
            model.eval()
            entry = {"processor": processor, "model": model, "kind": "seq2seq"}
        else:  # pragma: no cover - guarded above
            raise ValueError(f"unknown voice engine {engine_id!r}")
        entry["device"] = device
        entry["torch"] = torch
        _MODELS[engine_id] = entry
        _STATE["engine"] = engine_id
        _STATE["device"] = device
        _STATE["loaded_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        return entry
    except Exception as exc:
        _STATE["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _STATE["loading"] = None


def _resample(samples, src_rate: int, dst_rate: int):
    if src_rate == dst_rate or not len(samples):
        return samples
    np, _torch, _tf = _import_ml()
    samples = np.asarray(samples, dtype=np.float32)
    duration = len(samples) / float(src_rate)
    out_len = max(1, int(round(duration * dst_rate)))
    src_pos = np.linspace(0, len(samples) - 1, num=len(samples), dtype=np.float64)
    dst_pos = np.linspace(0, len(samples) - 1, num=out_len, dtype=np.float64)
    return np.interp(dst_pos, src_pos, samples).astype(np.float32)


def decode_audio(raw: bytes, content_type: str):
    """Decode a WAV or raw 16 kHz mono s16le PCM body into a float32 16 kHz array."""
    np, _torch, _tf = _import_ml()
    ctype = (content_type or "").split(";")[0].strip().lower()
    is_wav = ctype in ("audio/wav", "audio/x-wav", "audio/wave") or raw[:4] == b"RIFF"
    if is_wav:
        with wave.open(io.BytesIO(raw), "rb") as wav:
            channels = wav.getnchannels() or 1
            width = wav.getsampwidth()
            rate = wav.getframerate() or TARGET_RATE
            frames = wav.readframes(wav.getnframes())
        if width == 2:
            data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        elif width == 4:
            data = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
        elif width == 1:
            data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            raise ValueError(f"unsupported WAV sample width: {width} bytes")
        if channels > 1:
            usable = (len(data) // channels) * channels
            data = data[:usable].reshape(-1, channels).mean(axis=1)
        data = _resample(data, rate, TARGET_RATE)
    else:
        if len(raw) % 2:
            raw = raw[:-1]
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return np.ascontiguousarray(data, dtype=np.float32)


def _clean_text(text: str) -> str:
    text = (text or "").strip()
    for token in ("<|nospeech|>", "<|end_of_text|>", "<|start_of_transcript|>", "<|end_of_transcript|>"):
        text = text.replace(token, " ")
    return " ".join(text.split())


def _transcribe_locked(engine_id: str, audio) -> str:
    entry = _load_locked(engine_id)
    np, torch, _tf = _import_ml()
    device = entry["device"]
    processor = entry["processor"]
    model = entry["model"]
    if len(audio) < int(TARGET_RATE * 0.05):
        return ""
    with torch.inference_mode():
        if entry["kind"] == "ctc":
            sr = int(getattr(processor.feature_extractor, "sampling_rate", TARGET_RATE) or TARGET_RATE)
            samples = _resample(audio, TARGET_RATE, sr)
            try:
                inputs = processor([samples], sampling_rate=sr, device=device)
            except TypeError:
                inputs = processor([samples], sampling_rate=sr)
            inputs = inputs.to(device, dtype=model.dtype)
            outputs = model.generate(**inputs)
            text = processor.batch_decode(outputs, skip_special_tokens=True)[0]
        else:
            samples = _resample(audio, TARGET_RATE, TARGET_RATE)
            inputs = processor.apply_transcription_request(
                samples, language="en", transcript_mode="clean"
            )
            inputs = inputs.to(device, dtype=model.dtype)
            outputs = model.generate(**inputs)
            audio_chunk_index = inputs.get("audio_chunk_index") if hasattr(inputs, "get") else None
            if audio_chunk_index is not None:
                decoded = processor.decode(
                    outputs, skip_special_tokens=True, audio_chunk_index=audio_chunk_index
                )
            else:
                decoded = processor.decode(outputs, skip_special_tokens=True)
            text = decoded[0] if isinstance(decoded, (list, tuple)) else decoded
    del np
    return _clean_text(str(text))


def transcribe(engine_id: str, raw_audio: bytes, content_type: str) -> dict:
    engine_id = (engine_id or DEFAULT_ENGINE).strip().lower() or DEFAULT_ENGINE
    if engine_id not in ENGINES:
        raise ValueError(f"unknown voice engine {engine_id!r}; use one of {', '.join(ENGINES)}")
    started = time.time()
    audio = decode_audio(raw_audio, content_type)
    with _LOCK:
        text = _transcribe_locked(engine_id, audio)
    return {
        "ok": True,
        "engine": engine_id,
        "text": text,
        "ms": int(round((time.time() - started) * 1000)),
        "seconds": round(len(audio) / TARGET_RATE, 2),
    }


def warm(engine_id: str) -> dict:
    engine_id = (engine_id or DEFAULT_ENGINE).strip().lower() or DEFAULT_ENGINE
    if engine_id not in ENGINES:
        raise ValueError(f"unknown voice engine {engine_id!r}; use one of {', '.join(ENGINES)}")
    started = time.time()
    with _LOCK:
        _load_locked(engine_id)
    return {"ok": True, "engine": engine_id, "ms": int(round((time.time() - started) * 1000))}


def unload() -> dict:
    with _LOCK:
        _unload_locked()
    return health()


def health() -> dict:
    engines = {}
    for engine_id, spec in ENGINES.items():
        engines[engine_id] = {
            "id": engine_id,
            "label": spec["label"],
            "description": spec["description"],
            "model": spec["model"],
            "license": spec["license"],
            "loaded": _STATE["engine"] == engine_id,
        }
    return {
        "ok": True,
        "service": "agent-board-voice",
        "engine": _STATE["engine"],
        "loading": _STATE["loading"],
        "error": _STATE["error"],
        "device": _STATE["device"],
        "loaded_at": _STATE["loaded_at"],
        "default_engine": DEFAULT_ENGINE,
        "engines": engines,
    }


class VoiceHandler(BaseHTTPRequestHandler):
    server_version = "agent-board-voice/1.0"
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, status: int, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, status: int, message: str):
        self._send_json(status, {"ok": False, "error": message})

    def _read_body(self) -> bytes:
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            return b""
        try:
            length = int(length_raw)
        except ValueError:
            raise ValueError("invalid Content-Length") from None
        if length < 0 or length > MAX_BODY:
            raise ValueError(f"audio body is too large ({MAX_BODY // (1024 * 1024)} MB max)")
        return self.rfile.read(length) if length else b""

    def _handle(self, method: str):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query, keep_blank_values=True)
        try:
            if path in ("/health", "/"):
                if method != "GET":
                    return self._error(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                return self._send_json(HTTPStatus.OK, health())
            if path == "/warm":
                if method != "POST":
                    return self._error(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                raw = self._read_body()
                try:
                    body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return self._error(HTTPStatus.BAD_REQUEST, "body is not valid JSON")
                engine_id = body.get("engine") if isinstance(body, dict) else None
                result = warm(engine_id or DEFAULT_ENGINE)
                return self._send_json(HTTPStatus.OK, {**result, "status": health()})
            if path == "/unload":
                if method != "POST":
                    return self._error(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                self._read_body()
                return self._send_json(HTTPStatus.OK, unload())
            if path == "/transcribe":
                if method != "POST":
                    return self._error(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                engine_id = (qs.get("engine") or [None])[0] or DEFAULT_ENGINE
                raw = self._read_body()
                if not raw:
                    return self._send_json(HTTPStatus.OK, {"ok": True, "text": "", "engine": engine_id, "ms": 0})
                result = transcribe(engine_id, raw, self.headers.get("Content-Type") or "")
                return self._send_json(HTTPStatus.OK, result)
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        except ValueError as exc:
            return self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            traceback.print_exc()
            message = f"{type(exc).__name__}: {exc}"
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, message)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


class VoiceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="agent-board local voice recognition sidecar")
    parser.add_argument("--host", default=os.environ.get("AGENT_BOARD_VOICE_HOST") or DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    httpd = VoiceHTTPServer((args.host, args.port), VoiceHandler)
    print(
        f"agent-board voice service on http://{args.host}:{args.port} "
        f"(engines: {', '.join(ENGINES)}; default {DEFAULT_ENGINE})",
        flush=True,
    )
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
