import json

from fsva.metrics.report import report


def test_medians_per_stage_and_module_comparison() -> None:
    rows = [
        {
            "event": "turn",
            "fixed": False,
            "outcome": "completed",
            "turn_committed_ms": 600,
            "stt_final_ms": 420,
            "llm_first_token_ms": 900,
            "tts_first_audio_ms": 1100,
            "audio_sent_ms": 1110,
            "audio_heard_ms": 1200,
        },
        {
            "event": "turn",
            "fixed": False,
            "outcome": "completed",
            "turn_committed_ms": 620,
            "stt_final_ms": 400,
            "llm_first_token_ms": 1000,
            "tts_first_audio_ms": 1300,
            "audio_sent_ms": 1310,
            "audio_heard_ms": 1400,
        },
        {"event": "turn", "fixed": True, "outcome": "completed", "audio_heard_ms": 99999},
        {"event": "turn", "fixed": False, "outcome": "cancelled", "audio_heard_ms": 5},
        {"event": "earshot_turn", "response_ms": 1250},
        {"event": "earshot_turn", "response_ms": 1350},
    ]
    out = report(json.dumps(r) for r in rows)
    assert out["turns"] == 2
    assert out["median_ms"]["audio_heard_ms"] == 1300
    assert out["median_ms"]["turn_committed_ms"] == 610
    assert out["module_response_ms_median"] == 1300
