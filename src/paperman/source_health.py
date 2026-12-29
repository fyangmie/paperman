"""Cross-process host cooldowns. Missing articles are not service outages."""
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time

from paperman.progress import stage


@contextmanager
def state_for(key):
    root = Path(os.environ["PAPERMAN_HEALTH_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    path = root / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            state = {}
        yield state
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(path)


def deferred(host, until, reason):
    stage("source_deferred", source=os.environ.get("PAPERMAN_CURRENT_SOURCE", ""),
          host=host, retry_at=until, reason=reason)


def allow(key, host):
    if not os.environ.get("PAPERMAN_HEALTH_DIR") or host in {"doi.org", "dx.doi.org"}:
        return True
    now = time.time()
    with state_for(key) as state:
        until = max(state.get("until", 0), state.get("probe_until", 0))
        if until > now:
            deferred(host, until, state.get("reason", "cooldown"))
            return False
        if state.get("until", 0):
            # One worker probes recovery; interrupted probes expire automatically.
            state["probe_until"] = now + 120
        return True


def observe(key, host, *, status=None, error=None, challenge=False, retry_after=""):
    if not os.environ.get("PAPERMAN_HEALTH_DIR") or host in {"doi.org", "dx.doi.org"}:
        return
    bad = bool(error) or challenge or status == 429 or (isinstance(status, int) and status >= 500)
    now = time.time()
    with state_for(key) as state:
        if not bad:
            state.clear()
            return
        threshold = int(os.environ.get("PAPERMAN_COOLDOWN_THRESHOLD", "3"))
        seconds = float(os.environ.get("PAPERMAN_COOLDOWN_SECONDS", "120"))
        failures = state.get("failures", 0) + 1
        level = min(4, state.get("level", 0) + bool(state.get("probe_until", 0)))
        reason = "verification_page" if challenge else "rate_limit" if status == 429 else error or f"http_{status}"
        state.update(failures=failures, reason=reason, host=host, probe_until=0, level=level)
        if failures >= threshold or status == 429:
            delay = min(1800, seconds * 2 ** level)
            if retry_after:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    try:
                        delay = max(delay, (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds())
                    except (ValueError, TypeError, OverflowError):
                        pass
            state["until"] = max(state.get("until", 0), now + delay)
            deferred(host, state["until"], reason)
