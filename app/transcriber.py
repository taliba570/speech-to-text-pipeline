"""
transcriber.py
Wraps faster-whisper (CTranslate2-based, open-source reimplementation of
OpenAI Whisper -- chosen over vanilla openai-whisper for ~4x speed and lower
memory use on CPU, which matters a lot once you're processing long/many files).

A MockBackend is included so the pipeline is fully testable in environments
without internet access to download model weights (e.g. this sandbox) or
without a GPU. Swapping backends is a one-line change.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, asdict
from typing import Protocol


@dataclass
class Segment:
    start: float
    end: float
    text: str

    def to_dict(self):
        return asdict(self)


class ASRBackend(Protocol):
    def transcribe(self, wav_path: str) -> list[Segment]: ...


class FasterWhisperBackend:
    """Real backend. Requires model weights (downloaded on first use from
    Hugging Face Hub, then cached locally)."""

    def __init__(self, model_size: str = "small", device: str = "cpu", compute_type: str = "int8"):
        from faster_whisper import WhisperModel  # imported lazily so mock mode has no hard dependency
        self.model = WhisperModel(model_size, device=device, compute_type=compute_type)

    def transcribe(self, wav_path: str) -> list[Segment]:
        segments, _info = self.model.transcribe(
            wav_path,
            vad_filter=True,          # skip silence, improves both speed and accuracy
            word_timestamps=False,    # segment-level timestamps requested; flip on for word-level
        )
        return [Segment(start=s.start, end=s.end, text=s.text.strip()) for s in segments]


class MockBackend:
    """
    Deterministic stand-in used for local development/testing without model
    weights or a GPU. Produces plausible segment-level output (fixed-length
    pseudo-utterances) so the rest of the pipeline (chunk stitching, timestamp
    offsetting, JSON output) can be exercised end-to-end.
    """

    def __init__(self, words_per_segment: int = 8, segment_len_s: float = 4.0):
        self.segment_len_s = segment_len_s
        self._fake_bank = [
            "thanks for calling support, how can I help you today",
            "I've been having trouble logging into my account since yesterday",
            "let me pull up your account and take a look at that",
            "I see the issue, your password reset link had expired",
            "okay that makes sense, can you send me a new one",
            "sure, I've just sent a new reset link to your email",
            "great, thank you so much for your help today",
            "you're welcome, have a wonderful rest of your day",
        ]

    def transcribe(self, wav_path: str) -> list[Segment]:
        import audio_utils
        duration = audio_utils.probe_duration_seconds(wav_path)
        segments = []
        t = 0.0
        i = 0
        while t < duration:
            end = min(t + self.segment_len_s, duration)
            text = self._fake_bank[i % len(self._fake_bank)]
            segments.append(Segment(start=round(t, 2), end=round(end, 2), text=text))
            t = end
            i += 1
        return segments


def get_backend(mode: str = "auto") -> ASRBackend:
    """
    mode: "real" -> force faster-whisper (raises if weights can't be fetched)
          "mock" -> force the deterministic mock backend
          "auto" -> try real, fall back to mock (useful for dev boxes/CI without model access)
    """
    if mode == "mock":
        return MockBackend()
    if mode == "real":
        return FasterWhisperBackend()
    try:
        return FasterWhisperBackend()
    except Exception as e:
        print(f"[transcriber] Falling back to MockBackend (real model unavailable: {e})")
        return MockBackend()
