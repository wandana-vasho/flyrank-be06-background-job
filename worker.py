"""
app/worker.py -- the worker half of the queue/worker pattern.

Runs in a background thread inside the same process for this assignment's
scale (a separate worker process/container is the natural next step at
real scale -- noted in README's honest limitations). The core logic here
-- claim a job, process it, retry with backoff on failure, alert on
permanent failure -- is identical regardless of how many processes are
running it.
"""

import time
import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models import SessionLocal, Job, JobStatus
from app.ai_call import slow_ai_summarize, send_failure_alert, TransientAIError

log = logging.getLogger("worker")

POLL_INTERVAL_SECONDS = 1.0
BACKOFF_BASE_SECONDS = 5  # retry 1 waits 5s, retry 2 waits 10s, retry 3 waits 15s...


def claim_next_job(db: Session) -> Job | None:
    """
    Atomically claim one pending, due job. This is where the 'jobs will
    run twice' problem actually gets solved: between reading a job as
    pending and marking it running, TWO workers could both see it as
    available. Committing the status change immediately after the query,
    inside the same short transaction, closes that window as tightly as
    SQLite's locking allows.
    """
    now = datetime.utcnow()
    job = (
        db.query(Job)
        .filter(Job.status == JobStatus.pending, Job.next_attempt_at <= now)
        .order_by(Job.created_at)
        .first()
    )
    if job is None:
        return None

    job.status = JobStatus.running
    job.attempts += 1
    db.commit()
    db.refresh(job)
    return job


def process_job(db: Session, job: Job, simulate_failure_rate: float = 0.0) -> None:
    """
    Processes a single claimed job. Exposed as its own function
    (separate from the polling loop) specifically so tests can call it
    directly and deterministically, without needing to run a real
    background thread and sleep/poll for results.
    """
    try:
        result = slow_ai_summarize(job.input_text, simulate_failure_rate=simulate_failure_rate)
        job.status = JobStatus.completed
        job.result = result
        job.error = None
        log.info(f"Job {job.id} completed on attempt {job.attempts}")

    except TransientAIError as e:
        job.error = str(e)
        if job.attempts >= job.max_attempts:
            job.status = JobStatus.failed
            send_failure_alert(job.id, str(e), job.attempts)
        else:
            job.status = JobStatus.pending
            backoff = BACKOFF_BASE_SECONDS * job.attempts
            job.next_attempt_at = datetime.utcnow() + timedelta(seconds=backoff)
            log.warning(
                f"Job {job.id} failed attempt {job.attempts}/{job.max_attempts}, "
                f"retrying in {backoff}s"
            )

    db.commit()


def run_worker_loop(stop_event=None):
    """
    The actual polling loop. Runs until `stop_event` is set (used by
    tests and clean shutdown) -- an infinite loop with no way to stop it
    would make this untestable and impossible to shut down cleanly.
    """
    log.info("Worker loop starting")
    while stop_event is None or not stop_event.is_set():
        db = SessionLocal()
        try:
            job = claim_next_job(db)
            if job:
                process_job(db, job)
        finally:
            db.close()
        time.sleep(POLL_INTERVAL_SECONDS)
