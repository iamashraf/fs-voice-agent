"""Worker metrics are fed from the existing log events; payloads are unchanged."""

from __future__ import annotations

import logging

from fsva.metrics.events import WorkerMetrics
from fsva.metrics.log import log_event


def _metrics() -> tuple[WorkerMetrics, logging.Logger]:
    m = WorkerMetrics()
    log = logging.getLogger("fsva.test.metrics")
    log.handlers[:] = [m]
    log.setLevel(logging.INFO)
    log.propagate = False
    return m, log


def _line(m: WorkerMetrics, text: str) -> bool:
    return text in m.registry.render().splitlines()


def test_turn_event_fills_stage_histograms_in_seconds_and_turn_counter() -> None:
    m, log = _metrics()
    log_event(
        log,
        "turn",
        call_id="c",
        turn_id=1,
        outcome="completed",
        fixed=False,
        stt_final_ms=400,
        llm_first_token_ms=900,
        tts_first_audio_ms=1200,
        audio_heard_ms=1500,
    )
    log_event(log, "turn", call_id="c", turn_id=2, outcome="cancelled", fixed=False, stt_final_ms=300)
    assert _line(m, 'fsva_turns_total{outcome="completed"} 1')
    assert _line(m, 'fsva_turns_total{outcome="cancelled"} 1')
    assert _line(m, 'fsva_turn_stage_seconds_count{stage="stt_final"} 2')
    assert _line(m, 'fsva_turn_stage_seconds_bucket{stage="llm_first_token",le="1.0"} 1')
    assert _line(m, 'fsva_turn_stage_seconds_count{stage="audio_heard"} 1')


def test_unknown_turn_outcome_is_ignored_not_exposed() -> None:
    m, log = _metrics()
    log_event(log, "turn", call_id="c", turn_id=1, outcome="weird text", fixed=False)
    assert "weird" not in m.registry.render()


def test_call_finished_maps_end_reason_to_outcome() -> None:
    m, log = _metrics()
    for reason in ("hangup", "lost", "error", "transferred"):
        log_event(
            log,
            "call_finished",
            call_uuid=reason,
            reason=reason,
            turns=1,
            interruptions=0,
            dropped_frames=0,
            gap_frames=0,
        )
    for o in ("completed", "lost", "error", "transfer"):
        assert _line(m, f'fsva_calls_total{{outcome="{o}"}} 1')
    assert _line(m, 'fsva_calls_total{outcome="fallback"} 0')


def test_reply_failure_then_transfer_counts_as_fallback_and_transfer_ok() -> None:
    m, log = _metrics()
    log_event(log, "call_started", call_uuid="c", agent="support")
    log_event(log, "reply_failed", call_id="c", turn_id=1, stage="llm", error="boom")
    log_event(log, "call_action", call_id="c", kind="transfer", destination="x")
    log_event(
        log,
        "call_finished",
        call_uuid="c",
        reason="transferred",
        turns=1,
        interruptions=0,
        dropped_frames=0,
        gap_frames=0,
    )
    assert _line(m, 'fsva_calls_total{outcome="fallback"} 1')
    assert _line(m, 'fsva_transfers_total{result="ok"} 1')


def test_refused_transfer_is_counted_and_not_ok() -> None:
    m, log = _metrics()
    log_event(log, "call_action", call_id="c", kind="transfer", destination="x")
    log_event(log, "call_action_failed", call_id="c", error="no")
    log_event(
        log,
        "call_finished",
        call_uuid="c",
        reason="hangup",
        turns=1,
        interruptions=0,
        dropped_frames=0,
        gap_frames=0,
    )
    assert _line(m, 'fsva_transfers_total{result="refused"} 1')
    assert _line(m, 'fsva_transfers_total{result="ok"} 0')
    assert _line(m, 'fsva_calls_total{outcome="completed"} 1')


def test_interruptions_dropped_frames_and_provider_errors() -> None:
    m, log = _metrics()
    log_event(log, "interruption", call_id="c", turn_id=1, since_agent_ms=600, caller_dbfs=-20.0)
    log_event(log, "stt_error", call_id="c", error="x")
    log_event(log, "llm_error", call_id="c", turn_id=1, attempt=1, error="x")
    log_event(log, "tts_error", call_id="c", turn_id=1, attempt=1, error="x")
    log_event(
        log,
        "call_finished",
        call_uuid="c",
        reason="hangup",
        turns=1,
        interruptions=1,
        dropped_frames=7,
        gap_frames=0,
    )
    assert _line(m, "fsva_interruptions_total 1")
    assert _line(m, "fsva_input_frames_dropped_total 7")
    for p in ("stt", "llm", "tts"):
        assert _line(m, f'fsva_provider_errors_total{{provider="{p}"}} 1')


def test_log_event_payload_is_unchanged(caplog: object) -> None:
    import json

    log = logging.getLogger("fsva.test.payload")
    records: list[logging.LogRecord] = []

    class _H(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    log.handlers[:] = [_H()]
    log.setLevel(logging.INFO)
    log.propagate = False
    log_event(log, "turn", a=1)
    assert json.loads(records[0].getMessage()) == {"event": "turn", "a": 1}


def test_events_without_a_finished_call_leave_no_per_call_state() -> None:
    m, log = _metrics()
    for i in range(1000):
        log_event(log, "socket_refused", call_uuid=f"c{i}")
        log_event(log, "reservation_expired", call_uuid=f"r{i}")
        log_event(log, "call_action_failed", call_id=f"a{i}", error="x")
    assert m._flags == {}


def test_flags_are_dropped_when_the_call_finishes_or_the_reservation_expires() -> None:
    m, log = _metrics()
    log_event(log, "reply_failed", call_id="c1", turn_id=1, stage="llm", error="x")
    log_event(log, "reply_failed", call_id="c2", turn_id=1, stage="llm", error="x")
    assert set(m._flags) == {"c1", "c2"}
    log_event(log, "call_finished", call_uuid="c1", reason="hangup", dropped_frames=0)
    log_event(log, "reservation_expired", call_uuid="c2")
    assert m._flags == {}
