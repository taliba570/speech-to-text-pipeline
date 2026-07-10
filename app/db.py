"""
db.py
Job tracking table. Using SQLite here so the whole thing runs with zero
external setup; swap the DATABASE_URL for Postgres in production
(e.g. postgresql://user:pass@host/dbname) -- SQLAlchemy means no other
code changes.
"""
import datetime
import enum
import os

from sqlalchemy import create_engine, Column, String, Integer, DateTime, Text, Enum
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./transcription_jobs.db")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class TranscriptionJob(Base):
    __tablename__ = "transcription_jobs"

    id = Column(String, primary_key=True)               # job_id (uuid)
    original_filename = Column(String, nullable=False)
    audio_path = Column(String, nullable=False)         # local path or s3:// URI
    status = Column(Enum(JobStatus), default=JobStatus.QUEUED, nullable=False)
    error = Column(Text, nullable=True)
    retry_count = Column(Integer, default=0)
    result_path = Column(String, nullable=True)         # where the transcript JSON lives once done
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


def init_db():
    Base.metadata.create_all(bind=engine)


def get_session():
    return SessionLocal()
