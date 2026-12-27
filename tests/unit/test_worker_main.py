import pytest

from fsva.testing import test_agent
from fsva.turn.endpoint import TurnSettings
from fsva.worker.main import _agents, _turn


def test_agents_list_strips_whitespace_and_drops_empty_entries() -> None:
    assert _agents({"FSVA_AGENTS": " support , billing,,  "}) == ("support", "billing")
    assert _agents({}) == ("support",)
    assert _agents({"FSVA_AGENTS": " , "}) == ("support",)


def test_a_plugin_agent_that_fails_to_load_is_reported_by_type_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.worker import main

    def boom(name: str) -> None:
        raise RuntimeError("CANARY-33aa")

    monkeypatch.setattr(main, "load_agent", boom)
    with pytest.raises(SystemExit) as e:
        main._config({"FSVA_AGENTS": "x"}, None)
    assert "FSVA_AGENTS" in str(e.value) and "RuntimeError" in str(e.value)
    assert "CANARY-33aa" not in str(e.value)


def test_turn_commit_after_defaults_to_600() -> None:
    assert _turn({}) == TurnSettings()
    assert _turn({}).commit_after_ms == 600


def test_turn_commit_after_from_env() -> None:
    assert _turn({"FSVA_COMMIT_AFTER_MS": "450"}).commit_after_ms == 450


@pytest.mark.parametrize("bad", ["abc", "", "300", "100", "1501", "-5"])
def test_turn_commit_after_rejects_bad_values(bad: str) -> None:
    with pytest.raises(SystemExit, match="FSVA_COMMIT_AFTER_MS"):
        _turn({"FSVA_COMMIT_AFTER_MS": bad})


def test_turn_settings_reach_every_session() -> None:
    from fsva.clock import FakeClock
    from fsva.transport.fake import FakeCallAudio, FakeCallControl
    from fsva.worker.factory import build_session, fake_providers

    clock = FakeClock()
    audio = FakeCallAudio(clock)
    session = build_session(
        test_agent(),
        audio,
        FakeCallControl(audio, clock),
        fake_providers(clock),
        clock,
        turn=_turn({"FSVA_COMMIT_AFTER_MS": "450"}),
    )
    assert session._tracker._s.commit_after_ms == 450
