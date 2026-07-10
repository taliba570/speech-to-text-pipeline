"""
worker.py
Celery worker that actually runs transcription jobs off the queue.

Run with:
    celery -A app.worker worker --loglevel=info --concurrency=4

Retry strategy:
- Transient failures (e.g. a worker crash, an out-of-memory blip) get
  retried automatically with exponential backoff, up to MAX_RETRIES.
- After MAX_RETRIES, the job is marked FAILED with the error message
  attached, rather than retrying forever. A human (or an alerting rule
  on "status = failed") can decide whether to manually requeue it.
- Because our pipeline already splits long audio into independent chunks,
  a smarter version of this would retry only the failed chunk rather than
  the whole file -- noted below, not implemented here since it needs the
  pipeline's chunk loop to be split into its own sub-tasks.
"""
import json
import os
import sys
import traceback

from celery import Celery

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "transcription_pipeline"))

from app.db import get_session, TranscriptionJob, JobStatus, init_db
from app.storage import LocalStorage
from app import audio_utils
from app import transcriber

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
STORAGE_DIR = os.environ.get("STORAGE_DIR", os.path.join(os.path.dirname(__file__), "..", "storage"))
MAX_RETRIES = 3

celery_app = Celery("transcription", broker=REDIS_URL, backend=REDIS_URL)
celery_app.conf.update(
    task_acks_late=True,          # don't ack until task finishes -> a crashed worker's job gets requeued
    worker_prefetch_multiplier=1,  # don't let one worker hoard jobs while others sit idle
)

storage = LocalStorage(STORAGE_DIR)
init_db()


def _run_pipeline(audio_path: str, chunk_length_s: int = 600, overlap_s: int = 5) -> dict:
    """Same logic as transcription_pipeline/main.py's run_pipeline, inlined
    here so this worker file is self-contained for the reference example."""
    import shutil
    import tempfile
    import time

    t0 = time.time()
    workdir = tempfile.mkdtemp(prefix="job_")
    try:
        normalized_wav = os.path.join(workdir, "normalized.wav")
        audio_utils.normalize_to_wav(audio_path, normalized_wav)
        total_duration = audio_utils.probe_duration_seconds(normalized_wav)

        chunks = audio_utils.split_into_chunks(
            normalized_wav, os.path.join(workdir, "chunks"),
            chunk_length_s=chunk_length_s, overlap_s=overlap_s,
        )

        backend = transcriber.get_backend("auto")
        chunk_results = []
        for chunk in chunks:
            segments = backend.transcribe(chunk.path)
            chunk_results.append((chunk, segments))

        merged = []
        n_chunks = len(chunks)
        for idx, (chunk, segments) in enumerate(chunk_results):
            own_start = idx * chunk_length_s
            own_end = total_duration if idx == n_chunks - 1 else (idx + 1) * chunk_length_s
            for seg in segments:
                abs_start = seg.start + chunk.start_offset
                abs_end = seg.end + chunk.start_offset
                if own_start <= (abs_start + abs_end) / 2 < own_end:
                    merged.append({"start": round(abs_start, 2), "end": round(abs_end, 2), "text": seg.text})
        merged.sort(key=lambda s: s["start"])

        return {
            "duration_seconds": round(total_duration, 2),
            "num_chunks": len(chunks),
            "processing_time_seconds": round(time.time() - t0, 2),
            "segments": merged,
            "full_text": " ".join(s["text"] for s in merged),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@celery_app.task(bind=True, max_retries=MAX_RETRIES, default_retry_delay=10)
def transcribe_job(self, job_id: str):
    session = get_session()
    job = session.query(TranscriptionJob).get(job_id)
    if job is None:
        session.close()
        return

    job.status = JobStatus.PROCESSING
    session.commit()

    try:
        result = _run_pipeline(job.audio_path)
        result_path = storage.result_path(job_id)
        with open(result_path, "w") as f:
            json.dump(result, f, indent=2)

        job.status = JobStatus.DONE
        job.result_path = result_path
        job.error = None
        session.commit()

    except Exception as exc:
        job.retry_count += 1
        err_text = f"{exc}\n{traceback.format_exc()[-2000:]}"

        if self.request.retries < MAX_RETRIES:
            job.status = JobStatus.QUEUED
            job.error = f"retrying after error: {err_text}"
            session.commit()
            # exponential backoff: 10s, 20s, 40s...
            raise self.retry(exc=exc, countdown=10 * (2 ** self.request.retries))
        else:
            job.status = JobStatus.FAILED
            job.error = err_text
            session.commit()
    finally:
        session.close()
