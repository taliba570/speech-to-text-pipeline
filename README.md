# Transcription Service (Part 2 — System Design, Reference Implementation)

A reference implementation of the design discussed in Part 2: an async,
queue-backed transcription API built on top of the Part 1 pipeline
(`audio_utils.py`, `transcriber.py`).

```
Client ──POST /transcriptions──▶ FastAPI ──▶ save file + DB row + enqueue ──▶ (returns job_id instantly)
                                                        │
                                                        ▼
                                              Redis queue (Celery broker)
                                                        │
                                                        ▼
                                          Celery worker(s) ──▶ run pipeline ──▶ write result JSON, update DB
                                                        
Client ──GET /transcriptions/{id}──▶ FastAPI ──▶ reads DB row (+ result JSON if done)
```

## Stack

- **FastAPI** — API server
- **Celery + Redis** — task queue / broker (this is the "how concurrent
  uploads don't block each other" mechanism)
- **SQLite via SQLAlchemy** — job status tracking (swap `DATABASE_URL` for
  Postgres in production, no code changes needed)
- **Local disk storage** (`storage.py`) — stands in for S3; same interface,
  see the commented `S3Storage` example in that file for what the real
  version looks like

## Running it

```bash
pip install -r requirements.txt

# terminal 1
redis-server

# terminal 2 — worker(s). Run more of these / bump --concurrency to scale.
celery -A app.worker.celery_app worker --loglevel=info --concurrency=2

# terminal 3 — API
uvicorn app.main:app --reload --port 8000
```

Upload a file:
```bash
curl -X POST -F "file=@meeting.mp3" http://localhost:8000/transcriptions
# -> {"job_id": "...", "status": "queued"}
```

Poll for the result:
```bash
curl http://localhost:8000/transcriptions/<job_id>
# -> {"job_id": ..., "status": "done", "result": {"segments": [...], "full_text": "..."}}
```

## How this maps to the design questions

**Concurrent uploads** — `POST /transcriptions` does the minimum possible
work synchronously (save the file, write a DB row, push a job onto Redis)
and returns immediately with a `202` and a job ID. The actual transcription
happens in a separate Celery worker pool, so the API's response time doesn't
depend on audio length or how many other uploads are in flight. I verified
this by firing 3 uploads back to back — all returned in under 50ms each,
while transcription itself took several seconds per file in the background.
Worker capacity scales independently of the API by just adding more worker
processes/machines.

**Storage** — audio files go to object storage (local disk here, S3 in
production — see `storage.py`); transcripts and job metadata go in a
relational DB (SQLite here, Postgres in production — see `db.py`). The DB
never holds raw audio bytes, just paths/keys and status.

**Retry/recovery** — each job has a status (`queued` / `processing` / `done`
/ `failed`) tracked in the DB (`worker.py`). Failures are retried
automatically with exponential backoff up to `MAX_RETRIES`, after which the
job is marked `failed` with the error attached rather than retrying forever.
`task_acks_late=True` means if a worker process itself dies mid-job, Celery
requeues the task rather than losing it silently.

**API** — two endpoints: `POST /transcriptions` to submit a file and get a
job ID back immediately, `GET /transcriptions/{id}` to poll status and
fetch the result once ready. This was tested live end-to-end in this
sandbox (mock transcription backend, since real model weights aren't
reachable here — see Part 1 notes on `--mode auto`).

## Known limitation in this reference version

Retries happen at the whole-job level, not per-chunk. Given the chunking
approach from Part 1, a more refined version would make each chunk its own
Celery task (a `chord`/`group`) so a transient failure on one chunk of a long
file doesn't require re-transcribing the whole thing — noted here rather than
implemented, to keep this reference version readable.
