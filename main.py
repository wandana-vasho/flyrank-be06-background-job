"""
main.py -- the API half of the pattern.

POST /jobs accepts instantly (202) and never blocks on the slow AI call.
GET /jobs/{id} reports status. The worker thread (started at startup)
does the actual slow work, completely decoupled from any request.
"""

import os
import logging
import threading

from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.models import Base, engine, get_db, Job, JobStatus
from app.schemas import JobCreate, JobOut
from app.worker import run_worker_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Background Job Demo", version="1.0")

_stop_event = threading.Event()
_worker_thread: threading.Thread | None = None


@app.on_event("startup")
def start_worker():
    global _worker_thread
    if os.environ.get("TESTING"):
        # Tests call process_job directly for deterministic, fast
        # results -- a real polling thread would just be a race against
        # sleep() calls with no way to know when it's "done."
        return
    _worker_thread = threading.Thread(target=run_worker_loop, args=(_stop_event,), daemon=True)
    _worker_thread.start()


@app.on_event("shutdown")
def stop_worker():
    _stop_event.set()


@app.post("/jobs", response_model=JobOut, status_code=202)
def create_job(payload: JobCreate, db: Session = Depends(get_db)):
    """
    Accepts a job instantly and returns 202 -- the slow AI call NEVER
    runs on this request. Idempotency is enforced by the database's
    unique constraint on idempotency_key, not just an application-level
    check (which could race under concurrent requests) -- see the
    IntegrityError handling below.
    """
    existing = db.query(Job).filter(Job.idempotency_key == payload.idempotency_key).first()
    if existing:
        # Same key submitted again -- return the existing job, don't
        # create a duplicate. This is what makes retried client requests
        # (network blip, double-click, at-least-once delivery from an
        # upstream queue) safe.
        return existing

    job = Job(input_text=payload.text, idempotency_key=payload.idempotency_key)
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        # Race condition: two requests with the same brand-new key
        # arrived close enough together that both passed the check above
        # before either committed. The DB's unique constraint is the
        # real enforcement; this just returns the winner gracefully
        # instead of a 500.
        db.rollback()
        existing = db.query(Job).filter(Job.idempotency_key == payload.idempotency_key).first()
        return existing

    db.refresh(job)
    return job


@app.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.query(Job).filter(Job.id == job_id).first()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.get("/health")
def health():
    return {"status": "ok", "worker_alive": _worker_thread.is_alive() if _worker_thread else False}
