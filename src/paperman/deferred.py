"""Bounded, due-time retries interleaved with the remaining DOI queue."""
from collections import deque
import heapq
import time


class DeferredQueue:
    def __init__(self, dois, retries=2, clock=time.time, sleep=time.sleep):
        self.primary = deque(dois)
        self.waiting = []
        self.rounds = {}
        self.retries = retries
        self.clock = clock
        self.sleep = sleep

    def defer(self, doi, ready_at):
        count = self.rounds.get(doi, 0)
        if count >= self.retries:
            return False
        self.rounds[doi] = count + 1
        heapq.heappush(self.waiting, (max(self.clock() + 1, ready_at), doi))
        return True

    def __iter__(self):
        while self.primary or self.waiting:
            now = self.clock()
            if self.waiting and self.waiting[0][0] <= now:
                yield heapq.heappop(self.waiting)[1]
            elif self.primary:
                yield self.primary.popleft()
            else:
                self.sleep(min(5, max(0, self.waiting[0][0] - now)))


def cooling_events(events):
    hosts = {}
    for event in events:
        if event.get("stage") == "source_deferred":
            key = (event.get("source", ""), event.get("host", ""))
            hosts[key] = {k: event.get(k) for k in ("source", "host", "retry_at", "reason")}
    return list(hosts.values())
