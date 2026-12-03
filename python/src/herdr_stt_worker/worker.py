from __future__ import annotations

import argparse
import json
import logging
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

LOG = logging.getLogger("herdr_stt_worker")
GIGAAM_MODEL = "gigaam-v4-rnnt"
GIGAAM_MAX_SHORT_SECONDS = 30


@dataclass(frozen=True)
class TranscriptionSettings:
    beam_size: int = 3
    multilingual: bool = True
    vad_filter: bool = True
    min_silence_duration_ms: int = 500
    initial_prompt: str = ""
    condition_on_previous_text: bool = True
    word_timestamps: bool = False


def disable_onnx_telemetry() -> None:
    try:
        import onnxruntime

        onnxruntime.disable_telemetry_events()
    except (ImportError, AttributeError):
        LOG.debug("ONNX Runtime telemetry API is unavailable")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Long-lived speech recognition JSON-lines worker")
    parser.add_argument("--model", default="large-v3-turbo")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--compute-type", default="int8_float16")
    parser.add_argument("--cpu-compute-type", default="int8")
    parser.add_argument("--cpu-fallback", action="store_true")
    parser.add_argument("--beam-size", type=int, default=3)
    parser.add_argument("--multilingual", action="store_true")
    parser.add_argument("--no-vad-filter", action="store_true")
    parser.add_argument("--min-silence-duration-ms", type=int, default=500)
    parser.add_argument("--initial-prompt", default="")
    parser.add_argument("--no-condition-on-previous-text", action="store_true")
    parser.add_argument("--word-timestamps", action="store_true")
    parser.add_argument("--download-only", action="store_true")
    return parser.parse_args()


def emit(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def load_model(args: argparse.Namespace) -> tuple[Any, str, str]:
    if args.model == GIGAAM_MODEL:
        return load_gigaam(args)

    from faster_whisper import WhisperModel

    try:
        model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
        return model, args.device, args.compute_type
    except Exception as error:
        if not args.cpu_fallback or args.device == "cpu":
            raise
        LOG.warning("CUDA model load failed; falling back to CPU int8: %s", error)
        model = WhisperModel(args.model, device="cpu", compute_type=args.cpu_compute_type)
        return model, "cpu", args.cpu_compute_type


def load_gigaam(args: argparse.Namespace) -> tuple[Any, str, str]:
    try:
        import gigaam
    except ModuleNotFoundError as error:
        if error.name != "gigaam":
            raise
        raise RuntimeError(
            f"{GIGAAM_MODEL} requires the optional GigaAM dependencies. "
            "Rebuild with HERDR_STT_GIGAAM=1."
        ) from error

    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{GIGAAM_MODEL} requires {tool} on PATH")

    fp16_encoder = args.device.split(":", 1)[0] == "cuda"
    try:
        model = gigaam.load_model("v4_rnnt", device=args.device, fp16_encoder=fp16_encoder)
    except Exception as error:
        if not args.cpu_fallback or args.device == "cpu":
            raise
        LOG.warning("GigaAM model load failed on %s; falling back to CPU: %s", args.device, error)
        model = gigaam.load_model("v4_rnnt", device="cpu", fp16_encoder=False)
        return model, "cpu", "float32"
    return model, args.device, "float16" if fp16_encoder else "float32"


def request_audio_path(request: dict[str, Any]) -> str:
    audio_path = request.get("audio_path")
    if not isinstance(audio_path, str) or not audio_path:
        raise ValueError("audio_path must be a non-empty string")
    return audio_path


def transcribe(
    model: Any, request: dict[str, Any], settings: TranscriptionSettings
) -> dict[str, Any]:
    audio_path = request_audio_path(request)
    raw_hotwords = request.get("hotwords", [])
    if not isinstance(raw_hotwords, list) or not all(
        isinstance(word, str) for word in raw_hotwords
    ):
        raise ValueError("hotwords must be a list of strings")
    hotwords = ", ".join(dict.fromkeys(word.strip() for word in raw_hotwords if word.strip()))
    initial_prompt = request.get("initial_prompt", settings.initial_prompt)
    if not isinstance(initial_prompt, str):
        raise TypeError("initial_prompt must be a string")
    prompt, hotwords, truncated = prepare_hints(model, initial_prompt, hotwords)
    language = request.get("language")
    if language is not None:
        from faster_whisper.tokenizer import _LANGUAGE_CODES

        if not isinstance(language, str) or language not in _LANGUAGE_CODES:
            raise ValueError("language must be a supported Whisper language code or null")
    segments, info = model.transcribe(
        audio_path,
        task="transcribe",
        language=language,
        beam_size=settings.beam_size,
        multilingual=settings.multilingual and language is None,
        vad_filter=settings.vad_filter,
        vad_parameters={"min_silence_duration_ms": settings.min_silence_duration_ms},
        hotwords=hotwords or None,
        initial_prompt=prompt or None,
        condition_on_previous_text=settings.condition_on_previous_text,
        word_timestamps=settings.word_timestamps,
    )
    result = make_result(segments, info)
    result["context_truncated"] = truncated
    return result


def transcribe_gigaam(
    model: Any, request: dict[str, Any], settings: TranscriptionSettings
) -> dict[str, Any]:
    audio_path = request_audio_path(request)
    if request.get("language") not in (None, "ru", "en"):
        raise ValueError(f"{GIGAAM_MODEL} supports Russian and English (ru, en, or auto)")

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", "-i", audio_path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode:
        raise ValueError(f"Failed to read audio: {probe.stderr.strip()}")
    duration = probe.stdout.strip()
    if duration in ("", "N/A"):
        from gigaam.preprocess import SAMPLE_RATE, load_audio

        duration_seconds = len(load_audio(audio_path)) / SAMPLE_RATE
    else:
        duration_seconds = float(duration)

    if settings.vad_filter or duration_seconds >= GIGAAM_MAX_SHORT_SECONDS:
        decoded = model.transcribe_longform(
            audio_path,
            min_silence_duration=settings.min_silence_duration_ms / 1_000,
            word_timestamps=settings.word_timestamps,
        )["e2e"]
        segments = decoded.segments
        speech_seconds = sum(segment.end - segment.start for segment in segments)
    else:
        decoded = model.transcribe(audio_path, word_timestamps=settings.word_timestamps)["e2e"]
        segments = (
            [SimpleNamespace(text=decoded.text, start=0, end=duration_seconds, words=decoded.words)]
            if decoded.text
            else []
        )
        speech_seconds = duration_seconds
    info = SimpleNamespace(
        duration=duration_seconds,
        duration_after_vad=speech_seconds,
    )
    return make_result(segments, info, separator=" ")


def prepare_hints(model: Any, prompt: str, hotwords: str) -> tuple[Any, str, bool]:
    """Share Whisper's previous-text budget between context and hotwords.

    faster-whisper 1.2.1 otherwise caps each independently, which can consume the
    entire decoder window. Keep the start: hints are ordered by specificity.
    """
    tokenizer = getattr(model, "hf_tokenizer", None)
    if tokenizer is None:
        return prompt, hotwords, False
    budget = model.max_length // 2 - 1
    prompt_tokens = tokenizer.encode(" " + prompt.strip(), add_special_tokens=False).ids if prompt else []
    terms = [term.strip() for term in hotwords.split(",") if term.strip()]
    word_budget = budget // 2 if prompt_tokens else budget
    selected = []
    word_tokens = []
    for term in terms:
        candidate = tokenizer.encode(" " + ", ".join([*selected, term]), add_special_tokens=False).ids
        if len(candidate) > word_budget:
            break
        selected.append(term)
        word_tokens = candidate
    prompt_budget = budget - len(word_tokens)
    truncated = len(selected) < len(terms) or len(prompt_tokens) > prompt_budget
    return prompt_tokens[:prompt_budget], ", ".join(selected), truncated


def make_result(segments: Iterable[Any], info: Any, *, separator: str = "") -> dict[str, Any]:
    materialized = list(segments)
    text = separator.join(segment.text for segment in materialized).strip()
    segment_results = []
    for segment in materialized:
        words = getattr(segment, "words", None) or []
        segment_results.append(
            {
                "start": float(getattr(segment, "start", 0.0)),
                "end": float(getattr(segment, "end", 0.0)),
                "text": str(getattr(segment, "text", "")),
                "avg_logprob": _optional_float(getattr(segment, "avg_logprob", None)),
                "no_speech_prob": _optional_float(getattr(segment, "no_speech_prob", None)),
                "words": [
                    {
                        "start": float(getattr(word, "start", 0.0)),
                        "end": float(getattr(word, "end", 0.0)),
                        "word": str(getattr(word, "word", getattr(word, "text", ""))),
                        "probability": _optional_float(getattr(word, "probability", None)),
                    }
                    for word in words
                ],
            }
        )
    return {
        "text": text,
        "language": getattr(info, "language", None),
        "language_probability": getattr(info, "language_probability", None),
        "duration_seconds": float(getattr(info, "duration", 0.0)),
        "duration_after_vad_seconds": _optional_float(getattr(info, "duration_after_vad", None)),
        "segments": segment_results,
    }


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def serve(
    model: Any,
    settings: TranscriptionSettings,
    transcriber: Callable[[Any, dict[str, Any], TranscriptionSettings], dict[str, Any]],
) -> None:
    for line in sys.stdin:
        request: Any = None
        try:
            request = json.loads(line)
            request_id = request.get("id")
            if request.get("method") != "transcribe":
                raise ValueError(f"unknown method: {request.get('method')}")
            result = transcriber(model, request, settings)
            emit({"type": "response", "id": request_id, "ok": True, "result": result})
        except Exception as error:
            LOG.exception("transcription request failed")
            emit(
                {
                    "type": "response",
                    "id": request.get("id") if isinstance(request, dict) else None,
                    "ok": False,
                    "error": str(error),
                }
            )


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    disable_onnx_telemetry()
    args = parse_args()
    try:
        model, device, compute_type = load_model(args)
        if args.download_only:
            LOG.info("model %s is available on %s/%s", args.model, device, compute_type)
            return 0
        emit(
            {
                "type": "ready",
                "model": args.model,
                "device": device,
                "compute_type": compute_type,
            }
        )
        serve(
            model,
            TranscriptionSettings(
                beam_size=args.beam_size,
                multilingual=args.multilingual,
                vad_filter=not args.no_vad_filter,
                min_silence_duration_ms=args.min_silence_duration_ms,
                initial_prompt=args.initial_prompt,
                condition_on_previous_text=not args.no_condition_on_previous_text,
                word_timestamps=args.word_timestamps,
            ),
            transcribe_gigaam if args.model == GIGAAM_MODEL else transcribe,
        )
        return 0
    except Exception as error:
        LOG.exception("worker startup failed")
        emit({"type": "fatal", "error": str(error)})
        return 1
