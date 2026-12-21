"""Background worker: node health probes, replica lag, saga recovery."""

from __future__ import annotations

import logging
import threading
import time

from app.config import HEALTH_CHECK_INTERVAL_SECONDS
from app.database import all_node_names, flush_node, probe_node
from app.services.resilience import REGISTRY

log = logging.getLogger("monitor")

_stop = threading.Event()
_thread: threading.Thread | None = None
LAST_PROBE: dict[str, dict] = {}


def _loop() -> None:
    from app.services import saga

    tick = 0
    while not _stop.is_set():
        for node in all_node_names():
            before = REGISTRY.breaker(node).state
            LAST_PROBE[node] = probe_node(node)
            after = REGISTRY.breaker(node).state
            if before != after:
                REGISTRY.event("circuit", f"{node}: {before} -> {after}")
                if after == "CLOSED":
                    # The node is back: its pooled connections predate the
                    # outage and are dead, so drop them before traffic does.
                    flush_node(node)
        if tick % 5 == 0:
            try:
                result = saga.recover_stale()
                if result["examined"]:
                    REGISTRY.event("saga", f"recovery pass: {result}")
            except Exception as exc:  # primary down - try next time
                log.debug("saga recovery skipped: %s", exc)
        tick += 1
        _stop.wait(HEALTH_CHECK_INTERVAL_SECONDS)


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="cluster-monitor")
    _thread.start()


def stop() -> None:
    _stop.set()
