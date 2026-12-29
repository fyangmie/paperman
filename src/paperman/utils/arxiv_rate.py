"""Cross-process arXiv API pacing, with Retry-After-aware backoff."""
import json
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from paperman.progress import stage


def polite_get(client, url, *, rate_key="arxiv-api", source="arxiv_title", interval=10.0, **kwargs):
    if not getattr(client, "_health_allowed", lambda *a: True)(url, kwargs):
        return None
    import fcntl
    root = Path(os.environ.get("PAPERMAN_ARXIV_RATE_DIR", str(Path.home()/".cache/paperman")))
    root.mkdir(parents=True, exist_ok=True)
    with (root/(rate_key+".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = root/(rate_key+"-next.json")

        def update(value):
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps({"next": value}))
            tmp.replace(state)

        for attempt in range(2):
            if attempt and not getattr(client, "_health_allowed", lambda *a: True)(url, kwargs):
                return None
            try:
                deadline = json.loads(state.read_text()).get("next", 0)
            except (OSError, ValueError):
                deadline = 0
            wait = max(0, deadline-time.time())
            if wait:
                stage("rate_limit", source=source, outcome="waiting", seconds=round(wait, 1))
                time.sleep(wait)
            # Reserve before sending, even if an outer source deadline interrupts.
            update(time.time()+interval)
            try:
                response = client.sess.get(url, **kwargs)
                client._diagnose(url, resp=response)
            except requests.RequestException as exc:
                client._diagnose(url, error=type(exc).__name__)
                return None
            update(time.time()+interval)
            if response.status_code == 429:
                raw = response.headers.get("Retry-After", "")
                try:
                    delay = max(60, float(raw))
                except ValueError:
                    try:
                        delay = max(60, (parsedate_to_datetime(raw)-datetime.now(timezone.utc)).total_seconds())
                    except (TypeError, ValueError):
                        delay = 60
                update(time.time()+delay)
                stage("rate_limit", source=source, outcome="backoff", seconds=delay)
                response.close()
                continue
            try:
                response.raise_for_status()
                return response
            except requests.RequestException:
                response.close()
                return None
    return None
