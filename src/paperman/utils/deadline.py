"""Opt-in wall-clock source limits for native Linux/WSL batch subprocesses."""
import json
import math
import os
import signal
import threading
from contextlib import contextmanager


class SourceTimeout(BaseException):
    # Downloader exception handlers must not swallow the source deadline.
    pass


def source_budgets(value=None):
    data = json.loads(os.environ.get("PAPERMAN_SOURCE_BUDGETS", "{}") if value is None else value)
    allowed = {"open_access", "arxiv", "pmc", "scihub", "publisher", "arxiv_title"}
    if not isinstance(data, dict) or set(data) - allowed:
        raise ValueError("Source budgets must be a JSON object with known source names")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in data.values()):
        raise ValueError("Source budgets must be finite positive seconds")
    return data


@contextmanager
def source_deadline(seconds):
    if seconds is None:
        yield
        return
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Source budgets require the main thread on Linux/WSL")
    old_handler = signal.getsignal(signal.SIGALRM)
    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError("Cannot replace an existing process timer")
    def expired(signum, frame):
        raise SourceTimeout()
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)
