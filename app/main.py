"""
main.py (API server)
REST API for the transcription service.

Run with:
    uvicorn app.main:app --reload --port 8000

Endpoints:
    POST /transcriptions        upload a file, returns job_id immediately (202)
    GET  /transcriptions/{id}   poll status / get result once done

Concurrency model: this endpoint does the bare minimum synchronously (save
the file, write a DB row, push a task onto the queue) and returns right
away. The actual transcription work happens in a separate Celery worker
process/pool, so N people uploading at once just means N fast writes here
and N jobs sitting in the queue -- the API itself never blocks on
transcription, and worker capacity can scale independently (add more
worker processes/machines) without touching this app at all.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "transcription_pipeline"))

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import JSONResponse

from app.db import get_session, TranscriptionJob, JobStatus, init_db
from app.storage import LocalStorage
from app.worker import transcribe_job, STORAGE_DIR

app = FastAPI(title="Transcription Service")
storage = LocalStorage(STORAGE_DIR)
init_db()

ALLOWED_EXTENSIONS = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".mp4", ".mov"}
MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500MB, adjust as needed


@app.post("/transcriptions", status_code=202)
async def create_transcription(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"Unsupported file extension '{ext}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}")

    # Save to storage (local disk here; S3 in production -- see storage.py).
    # Note: for very large files in a real deployment, you'd want the client
    # to upload directly to S3 via a presigned URL instead of proxying the
    # bytes through this API process.
    job_id, stored_path = storage.save_upload(file.file, file.filename)

    session = get_session()
    try:
        job = TranscriptionJob(
            id=job_id,
            original_filename=file.filename,
            audio_path=stored_path,
            status=JobStatus.QUEUED,
        )
        session.add(job)
        session.commit()
    finally:
        session.close()

    # Hand off to the queue and return immediately -- this is what lets
    # concurrent uploads not block on each other or on transcription time.
    transcribe_job.delay(job_id)

    return {"job_id": job_id, "status": "queued"}


@app.get("/transcriptions/{job_id}")
def get_transcription(job_id: str):
    session = get_session()
    try:
        job = session.query(TranscriptionJob).get(job_id)
        if job is None:
            raise HTTPException(404, "job not found")

        response = {
            "job_id": job.id,
            "status": job.status.value,
            "original_filename": job.original_filename,
            "retry_count": job.retry_count,
        }

        if job.status == JobStatus.DONE and job.result_path and os.path.exists(job.result_path):
            import json
            with open(job.result_path) as f:
                response["result"] = json.load(f)
        elif job.status == JobStatus.FAILED:
            response["error"] = job.error

        return JSONResponse(response)
    finally:
        session.close()


@app.get("/health")
def health():
    return {"status": "ok"}
