"""
storage.py
Thin storage abstraction. Implemented here with local disk so the whole
service runs without cloud credentials, but the interface is exactly what
you'd want backed by S3 in production -- swap LocalStorage for S3Storage
and nothing else in the app needs to change.
"""
import os
import shutil
import uuid


class LocalStorage:
    """Dev/local substitute for S3. Same interface an S3-backed class would have."""

    def __init__(self, base_dir: str):
        self.uploads_dir = os.path.join(base_dir, "uploads")
        self.results_dir = os.path.join(base_dir, "results")
        os.makedirs(self.uploads_dir, exist_ok=True)
        os.makedirs(self.results_dir, exist_ok=True)

    def save_upload(self, file_obj, original_filename: str) -> tuple[str, str]:
        """Save an uploaded file. Returns (job_id, stored_path)."""
        job_id = str(uuid.uuid4())
        ext = os.path.splitext(original_filename)[1] or ".bin"
        stored_path = os.path.join(self.uploads_dir, f"{job_id}{ext}")
        with open(stored_path, "wb") as out:
            shutil.copyfileobj(file_obj, out)
        return job_id, stored_path

    def result_path(self, job_id: str) -> str:
        return os.path.join(self.results_dir, f"{job_id}.json")


# --- What an S3-backed version would look like (not wired up, no AWS creds here) ---
#
# class S3Storage:
#     def __init__(self, bucket: str):
#         import boto3
#         self.s3 = boto3.client("s3")
#         self.bucket = bucket
#
#     def save_upload(self, file_obj, original_filename: str) -> tuple[str, str]:
#         job_id = str(uuid.uuid4())
#         key = f"uploads/{job_id}{os.path.splitext(original_filename)[1]}"
#         self.s3.upload_fileobj(file_obj, self.bucket, key)
#         return job_id, f"s3://{self.bucket}/{key}"
#
#     def result_path(self, job_id: str) -> str:
#         return f"s3://{self.bucket}/results/{job_id}.json"
#
# Workers would then need to download the object to local disk before handing
# it to ffmpeg (ffmpeg can't read s3:// paths directly), transcribe, then
# upload the resulting JSON back up. Everything else in this service --
# the API, the DB rows, the job states -- stays identical either way.
