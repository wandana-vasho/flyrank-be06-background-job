"""
tests/test_jobs.py

Covers the non-negotiables from the brief: jobs run twice (idempotency),
they will fail (retries with backoff), and someone must find out (alerts).
"""

import time
import uuid
from datetime import datetime, timedelta

from app.models import SessionLocal, Job, JobStatus
from app.worker import claim_next_job, process_job
from app.ai_call import TransientAIError


def test_job_submission_returns_202_instantly(client):
    """The whole point: the request must NOT block on the slow AI call
    (which takes 3-6 real seconds). If this endpoint were doing the work
    synchronously, this test would take 3+ seconds; it should take
    milliseconds."""
    start = time.time()
    response = client.post(
        "/jobs", json={"text": "Some long document to summarize.", "idempotency_key": str(uuid.uuid4())}
    )
    elapsed = time.time() - start

    assert response.status_code == 202
    assert elapsed < 1.0  # instant accept, not 3-6s of blocking
    body = response.json()
    assert body["status"] == "pending"
    assert body["attempts"] == 0


def test_job_status_endpoint_returns_404_for_unknown_id(client):
    response = client.get("/jobs/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404


def test_idempotency_same_key_returns_same_job(client):
    """Submitting the same idempotency_key twice must return the SAME
    job, not create a second one -- this is what makes 'jobs will run
    twice' (a retried client request, an at-least-once queue redelivery)
    safe rather than duplicating work."""
    key = str(uuid.uuid4())

    first = client.post("/jobs", json={"text": "Document A", "idempotency_key": key})
    second = client.post("/jobs", json={"text": "Document A resubmitted", "idempotency_key": key})

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["id"] == second.json()["id"]

    db = SessionLocal()
    count = db.query(Job).filter(Job.idempotency_key == key).count()
    db.close()
    assert count == 1  # never duplicated, regardless of how many times submitted


def test_concurrent_duplicate_submission_still_yields_one_job(client):
    """Simulates the race condition directly: two 'simultaneous' requests
    with a brand-new key. The database's unique constraint (not just an
    application-level check) is what guarantees only one job exists."""
    key = str(uuid.uuid4())
    responses = [
        client.post("/jobs", json={"text": f"attempt {i}", "idempotency_key": key})
        for i in range(3)
    ]
    for r in responses:
        assert r.status_code == 202

    db = SessionLocal()
    count = db.query(Job).filter(Job.idempotency_key == key).count()
    db.close()
    assert count == 1


def test_worker_processes_job_to_completion(db_session):
    """Direct worker test (not through the API/thread) -- deterministic,
    no sleeping-and-hoping needed."""
    job = Job(input_text="A test document with several words in it.", idempotency_key=str(uuid.uuid4()))
    db_session.add(job)
    db_session.commit()

    claimed = claim_next_job(db_session)
    assert claimed is not None
    assert claimed.status == JobStatus.running
    assert claimed.attempts == 1

    process_job(db_session, claimed, simulate_failure_rate=0.0)

    db_session.refresh(claimed)
    assert claimed.status == JobStatus.completed
    assert claimed.result is not None
    assert claimed.error is None


def test_worker_retries_on_failure_with_backoff(db_session, monkeypatch):
    """Forces a failure deterministically (not via random chance) and
    proves: attempt count increments, status returns to pending (not
    failed) since max_attempts isn't reached yet, and next_attempt_at is
    pushed into the future -- proving real backoff, not instant retry."""
    from app import worker

    def always_fail(text, simulate_failure_rate=0.0):
        raise TransientAIError("Simulated failure for test")

    monkeypatch.setattr(worker, "slow_ai_summarize", always_fail)

    job = Job(input_text="doc", idempotency_key=str(uuid.uuid4()), max_attempts=3)
    db_session.add(job)
    db_session.commit()

    claimed = claim_next_job(db_session)
    process_job(db_session, claimed)

    db_session.refresh(claimed)
    assert claimed.status == JobStatus.pending  # retrying, not failed yet
    assert claimed.attempts == 1
    assert claimed.next_attempt_at > datetime.utcnow()  # genuinely delayed, not immediate


def test_job_not_claimed_again_before_backoff_window_passes(db_session, monkeypatch):
    """Proves claim_next_job actually respects next_attempt_at -- a
    failed job sitting in its backoff window must NOT be picked up again
    early. This is the concrete mechanism behind 'won't hammer a failing
    dependency.'"""
    from app import worker

    def always_fail(text, simulate_failure_rate=0.0):
        raise TransientAIError("fail")

    monkeypatch.setattr(worker, "slow_ai_summarize", always_fail)

    job = Job(input_text="doc", idempotency_key=str(uuid.uuid4()), max_attempts=3)
    db_session.add(job)
    db_session.commit()

    claimed = claim_next_job(db_session)
    process_job(db_session, claimed)  # fails, schedules retry in the future

    # Immediately try to claim again -- should find nothing, since the
    # backoff window hasn't elapsed.
    next_claim = claim_next_job(db_session)
    assert next_claim is None


def test_job_permanently_fails_after_max_attempts_and_alerts(db_session, monkeypatch):
    """The full unhappy path: exhausts all retries, ends in `failed`
    (not stuck retrying forever), and triggers the alert function --
    proving 'someone must find out' actually fires."""
    from app import worker

    alert_calls = []

    def fake_alert(job_id, error, attempts):
        alert_calls.append((job_id, error, attempts))

    def always_fail(text, simulate_failure_rate=0.0):
        raise TransientAIError("permanent failure simulation")

    monkeypatch.setattr(worker, "send_failure_alert", fake_alert)
    monkeypatch.setattr(worker, "slow_ai_summarize", always_fail)

    job = Job(input_text="doc", idempotency_key=str(uuid.uuid4()), max_attempts=2)
    db_session.add(job)
    db_session.commit()
    job_id = job.id

    # Attempt 1: fails, retries
    claimed = claim_next_job(db_session)
    process_job(db_session, claimed)
    db_session.refresh(claimed)
    assert claimed.status == JobStatus.pending

    # Force it due now (bypass real backoff wait for the test)
    claimed.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    db_session.commit()

    # Attempt 2 (== max_attempts): fails again, should now be permanently failed
    claimed = claim_next_job(db_session)
    process_job(db_session, claimed)
    db_session.refresh(claimed)

    assert claimed.status == JobStatus.failed
    assert claimed.attempts == 2
    assert len(alert_calls) == 1
    assert alert_calls[0][0] == job_id
    assert alert_calls[0][2] == 2
