"""
app/models.py -- the job queue's data model.

A Job row IS the queue. No external broker needed for this assignment's
scale -- the worker polls this table directly. This also means the queue
survives a server restart (unlike in-memory task queues), and every job's
full history (attempts, errors, timestamps) is inspectable with a normal
SQL query.
"""

import uuid
import enum
from datetime import datetime

from sqlalchemy import create_engine, Column, String, DateTime, Integer, Text, Enum
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = "sqlite:///./jobs.db"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def new_uuid() -> str:
    return str(uuid.uuid4())


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class JobStatus(str, enum.Enum):
    pending = "pending"      # waiting for a worker to pick it up
    running = "running"      # a worker is actively processing it
    completed = "completed"  # succeeded, result is available
    failed = "failed"        # exhausted all retries, permanently failed


class Job(Base):
    __tablename__ = "jobs"

    id = Column(String(36), primary_key=True, default=new_uuid)
    # Client-supplied key. Unique constraint is what makes idempotency
    # real: the database itself refuses a second job with the same key,
    # rather than relying on application code to remember to check.
    idempotency_key = Column(String, unique=True, nullable=False, index=True)

    input_text = Column(Text, nullable=False)
    status = Column(Enum(JobStatus), nullable=False, default=JobStatus.pending, index=True)
    result = Column(Text, nullable=True)
    error = Column(Text, nullable=True)

    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=3)
    # Jobs aren't picked up again until this time -- this is how backoff
    # is implemented: a failed attempt pushes this forward instead of
    # retrying instantly and hammering whatever failed.
    next_attempt_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
