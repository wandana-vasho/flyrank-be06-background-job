"""
app/ai_call.py -- the slow operation this whole assignment exists to move
off the request path.

This simulates a real AI summarization call (the same shape as a
Portkey/Anthropic API call from A6): it takes several real seconds and
can genuinely fail. Swap the body of `slow_ai_summarize` for a real
`client.messages.create(...)` call and nothing else in this codebase
needs to change -- that's the point of isolating it in one function.
"""

import time
import random
import logging

log = logging.getLogger("ai_call")


class TransientAIError(Exception):
    """Simulates the kind of error a real AI API throws sometimes --
    rate limit, timeout, momentary service issue. Worth retrying."""
    pass


def slow_ai_summarize(text: str, simulate_failure_rate: float = 0.0) -> str:
    """
    Simulates a slow AI summarization call: takes 3-6 real seconds
    (representative of a real LLM call's latency), and can randomly fail
    to exercise the retry path honestly (used by tests and the demo --
    defaults to 0 so normal operation doesn't randomly fail).
    """
    log.info(f"Calling AI summarizer on {len(text)} chars of input...")
    time.sleep(random.uniform(3, 6))

    if simulate_failure_rate > 0 and random.random() < simulate_failure_rate:
        raise TransientAIError("Simulated transient failure (rate limit / timeout)")

    word_count = len(text.split())
    return f"Summary ({word_count} words -> ~{max(1, word_count // 10)} words): {text[:80]}..."


def send_failure_alert(job_id: str, error: str, attempts: int) -> None:
    """
    The 'someone must find out' requirement. Deliberately loud and
    findable -- logged at CRITICAL, not just info, so it stands out in
    any log aggregator. Swap this for a real Slack/email webhook without
    touching the worker loop that calls it.
    """
    log.critical(
        f"[ALERT] Job {job_id} permanently failed after {attempts} attempts. "
        f"Last error: {error}. This requires human attention."
    )
