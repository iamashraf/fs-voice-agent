"""Prometheus metrics fed from the structured log events (see log_event).

Only fixed label values are used. Call ids are used as internal dict keys, never as labels.
"""

from __future__ import annotations

import logging
from typing import Any

from fsva.metrics.prom import Counter, Gauge, Histogram, Registry

STAGES = ("stt_final", "llm_first_token", "tts_first_audio", "audio_heard")
BUCKETS = (0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10)
CALL_OUTCOMES = ("completed", "fallback", "transfer", "error", "lost")
TURN_OUTCOMES = ("completed", "cancelled")
PROVIDER_EVENTS = {"stt_error": "stt", "llm_error": "llm", "tts_error": "tts"}


class DispatcherMetrics:
    def __init__(self) -> None:
        r = self.registry = Registry()
        self.workers = Gauge(
            "fsva_dispatcher_workers",
            "Known workers by state.",
            {"state": ("healthy", "unhealthy", "draining")},
            registry=r,
        )
        self.placements = Counter(
            "fsva_dispatcher_placements_total",
            "Call placements.",
            {"outcome": ("ok", "no_capacity", "refused", "error")},
            registry=r,
        )
        self.expired = Counter(
            "fsva_dispatcher_reservation_expired_total", "Reservations nobody claimed.", registry=r
        )
        self.retries = Counter(
            "fsva_dispatcher_retries_total", "Placements that tried a second worker.", registry=r
        )
        self.worker_replaced = Counter(
            "fsva_dispatcher_worker_replaced_total",
            "Worker sockets closed because the id was taken over.",
            registry=r,
        )
        self.worker_auth_refused = Counter(
            "fsva_dispatcher_worker_auth_refused_total",
            "Worker control sockets refused for a bad key.",
            registry=r,
        )


class WorkerMetrics(logging.Handler):
    """Attach to the logger a worker and its sessions log to."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        r = self.registry = Registry()
        self.active = Gauge("fsva_worker_calls_active", "Calls running now.", registry=r)
        self.capacity = Gauge("fsva_worker_capacity", "Most calls this worker accepts.", registry=r)
        self.calls = Counter("fsva_calls_total", "Finished calls.", {"outcome": CALL_OUTCOMES}, registry=r)
        self.turns = Counter("fsva_turns_total", "Turns.", {"outcome": TURN_OUTCOMES}, registry=r)
        self.stage = Histogram(
            "fsva_turn_stage_seconds",
            "Seconds from the end of caller speech to each stage.",
            {"stage": STAGES},
            buckets=BUCKETS,
            registry=r,
        )
        self.interruptions = Counter("fsva_interruptions_total", "Caller barge-ins.", registry=r)
        self.dropped = Counter("fsva_input_frames_dropped_total", "Caller audio frames dropped.", registry=r)
        self.errors = Counter(
            "fsva_provider_errors_total",
            "Provider failures.",
            {"provider": ("stt", "llm", "tts")},
            registry=r,
        )
        self.transfers = Counter(
            "fsva_transfers_total", "Transfers asked for.", {"result": ("ok", "refused")}, registry=r
        )
        self._flags: dict[str, set[str]] = {}  # per call: fallback, transfer

    def emit(self, record: logging.LogRecord) -> None:
        event = getattr(record, "fsva_event", None)
        if event is None:
            return
        f: dict[str, Any] = record.fsva_fields  # type: ignore[attr-defined]
        cid = str(f.get("call_id") or f.get("call_uuid") or "")
        if event == "turn":
            self._turn(f)
        elif event == "interruption":
            self.interruptions.inc()
        elif event in PROVIDER_EVENTS:
            self.errors.inc(provider=PROVIDER_EVENTS[event])
        elif event in ("reply_failed", "drain_transfer"):
            self._flags.setdefault(cid, set()).add("fallback")
        elif event == "call_action" and f.get("kind") == "transfer":
            self._flags.setdefault(cid, set()).add("transfer")
        elif event == "call_action_failed" and "transfer" in self._flags.get(cid, ()):
            self._flags[cid].discard("transfer")
            self.transfers.inc(result="refused")
        elif event == "reservation_expired":
            self._flags.pop(cid, None)
        elif event == "call_finished":
            self._finish(str(f.get("reason")), self._flags.pop(cid, set()))
            self.dropped.inc(max(int(f.get("dropped_frames") or 0), 0))

    def _turn(self, f: dict[str, Any]) -> None:
        if f.get("outcome") in TURN_OUTCOMES:
            self.turns.inc(outcome=f["outcome"])
        for s in STAGES:
            ms = f.get(f"{s}_ms")
            if isinstance(ms, int | float):
                self.stage.observe(max(ms, 0) / 1000, stage=s)

    def _finish(self, reason: str, flags: set[str]) -> None:
        moved = "transfer" in flags and reason in ("hangup", "transferred")
        if moved:
            self.transfers.inc(result="ok")
        if reason in ("transferred", "hangup") and (moved or reason == "transferred"):
            self.calls.inc(outcome="fallback" if "fallback" in flags else "transfer")
        elif reason == "hangup":
            self.calls.inc(outcome="completed")
        else:
            self.calls.inc(outcome="lost" if reason == "lost" else "error")
