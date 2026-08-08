# Your First Background Job

**Wandana Vasho · Backend AI Engineering · BE-06**

Moves a slow operation (a simulated AI summarization call, same shape as
a real Portkey/Anthropic call) out of the request path. The endpoint
answers instantly with `202`, a background worker does the actual work,
and a status endpoint reports the result.

## The pattern

```
POST /jobs
  └─► instant 202, job created as "pending"
       (the slow AI call has NOT run yet)

Worker thread (polling loop, separate from any request)
  └─► claims the next due, pending job
  └─► calls the slow AI function
  └─► success  → status = completed, result stored
  └─► failure  → attempts < max?  → status = pending, retry after backoff
               → attempts == max? → status = failed, ALERT fired

GET /jobs/:id
  └─► reports current status: pending / running / completed / failed
```

## The three non-negotiables

**Jobs will run twice (idempotency).** The client supplies an
`idempotency_key`. The database has a **unique constraint** on that
column — not just an application-level check, which can race under
concurrent requests. Submitting the same key twice (or three times)
always returns the same job, never creates a duplicate. See
`test_idempotency_same_key_returns_same_job` and
`test_concurrent_duplicate_submission_still_yields_one_job`.

**Jobs will fail (retries).** A failed job goes back to `pending`, but
with `next_attempt_at` pushed into the future — real backoff, not an
instant retry loop. `claim_next_job` only picks up jobs that are both
`pending` AND due (`next_attempt_at <= now`), so a failing job can't be
hammered. After `max_attempts`, it's marked `failed` permanently rather
than retrying forever. See `test_worker_retries_on_failure_with_backoff`
and `test_job_not_claimed_again_before_backoff_window_passes`.

**Someone must find out (alerts).** Permanent failure calls
`send_failure_alert`, logged at `CRITICAL` level so it stands out in any
log aggregator. Swappable for a real Slack/email webhook without
touching the worker loop. See
`test_job_permanently_fails_after_max_attempts_and_alerts`.

## Setup

```bash
pip install -r requirements.txt
python -m uvicorn main:app --reload
```

The worker thread starts automatically with the app — no separate
process needed for this assignment's scale (see "Honest limitations").

## Try it

```bash
# Submit a job -- returns instantly, even though the AI call takes 3-6s
curl -i -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -d '{"text": "A long document that needs summarizing.", "idempotency_key": "demo-1"}'

# Copy the "id" from the response, then poll it:
curl http://localhost:8000/jobs/<id>

# Poll again a few seconds later -- status moves pending -> running -> completed
```

Try submitting the same `idempotency_key` twice — you'll get the same
job back both times, proven by the identical `id`.

## Running tests

```bash
TESTING=1 pytest -v
```

`TESTING=1` stops the app from starting a real background thread during
tests — tests call the worker's `process_job` function directly instead,
which is deterministic and fast rather than sleeping and hoping a real
thread got to it in time.

## Honest limitations

- **Single-process worker thread**, not a separate worker service. Fine
  for this assignment's scale; a real production system would run the
  worker as its own process/container so it can scale independently of
  the API and survive an API restart without losing in-flight work.
- **SQLite-backed queue**, not Redis/RabbitMQ/SQS. The claim-and-lock
  pattern in `claim_next_job` works correctly for a single worker thread,
  but SQLite's locking isn't built for many concurrent workers at real
  scale — a real system would use `SELECT ... FOR UPDATE SKIP LOCKED`
  (Postgres) or a dedicated queue service.
- **The AI call is simulated**, not a real Portkey/Anthropic API call —
  intentional, so this doesn't require an API key to run or test. The
  function is isolated in `app/ai_call.py` specifically so swapping in a
  real call touches nothing else in the codebase.
