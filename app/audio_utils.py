"""
audio_utils.py
Handles: format normalization (any container/codec -> clean WAV) and
splitting long audio into overlapping chunks for scalable transcription.
"""
import math
import os
import subprocess
from dataclasses import dataclass

TARGET_SR = 16000  # Whisper-family models are trained on 16kHz mono audio


def probe_duration_seconds(path: str) -> float:
    """Use ffprobe to get duration without decoding the whole file into memory."""
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", path,
        ],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def normalize_to_wav(input_path: str, output_path: str, sr: int = TARGET_SR) -> str:
    """
    Convert ANY input format (mp3, m4a, aac, ogg, flac, wav, video containers, etc.)
    into a canonical mono/16kHz/PCM16 WAV file.

    Why normalize instead of branching per-format:
    - ffmpeg already understands ~every container/codec, so we don't need
      format-specific code paths.
    - The ASR model only cares about the decoded waveform, not the source
      format, so converting everything to one canonical representation up
      front keeps the rest of the pipeline format-agnostic.
    - Downmixing to mono + resampling to 16kHz here (once) is cheaper and
      more predictable than trusting each model backend to do it (or to do
      it correctly).
    """
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-ac", "1",            # mono
        "-ar", str(sr),        # resample
        "-c:a", "pcm_s16le",   # uncompressed PCM -> no lossy re-encode artifacts
        "-vn",                 # drop any video stream (covers video files w/ audio track)
        output_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed to normalize '{input_path}':\n{result.stderr[-2000:]}"
        )
    return output_path


@dataclass
class Chunk:
    path: str
    start_offset: float  # seconds, position of this chunk's t=0 in the original file
    index: int


def split_into_chunks(
    wav_path: str,
    out_dir: str,
    chunk_length_s: int = 600,   # 10 minutes per chunk
    overlap_s: int = 5,          # overlap so words at a boundary aren't cut mid-word
) -> list[Chunk]:
    """
    Split a normalized WAV into fixed-length, overlapping chunks using ffmpeg's
    stream copy/seek (fast, no re-encoding needed since source is already PCM WAV).

    Overlap strategy:
    Each chunk after the first starts `overlap_s` seconds before its "true"
    boundary. When we reassemble transcripts, we trim text whose timestamps
    fall inside the overlap region of a *previous* chunk's tail, keeping the
    version from the chunk where that audio is NOT at the very edge (edges are
    where ASR models are least accurate, since they lose context).
    """
    duration = probe_duration_seconds(wav_path)
    os.makedirs(out_dir, exist_ok=True)

    if duration <= chunk_length_s:
        return [Chunk(path=wav_path, start_offset=0.0, index=0)]

    n_chunks = math.ceil(duration / chunk_length_s)
    chunks = []
    for i in range(n_chunks):
        true_start = i * chunk_length_s
        start = max(0.0, true_start - (overlap_s if i > 0 else 0))
        length = min(chunk_length_s + overlap_s, duration - start)
        out_path = os.path.join(out_dir, f"chunk_{i:03d}.wav")
        cmd = [
            "ffmpeg", "-y", "-ss", str(start), "-t", str(length),
            "-i", wav_path, "-c", "copy", out_path,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed to chunk audio:\n{result.stderr[-2000:]}")
        chunks.append(Chunk(path=out_path, start_offset=start, index=i))
    return chunks
