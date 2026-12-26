"""TextRunner with the rule-based test double, and the SipRunner log parser."""

from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from fsva.agents.support import agent
from fsva.evals.checks import run_checks
from fsva.evals.fakes import RuleLlm
from fsva.evals.model import load_cases
from fsva.evals.runners import SipRunner, TextRunner
from fsva.providers.base import ChatMessage, LlmEvent, TokenDelta, ToolSchema

ROOT = Path(__file__).resolve().parents[2]
UUID = "c810992b-d230-493f-967f-9851f6a62f18"
LOG = (
    '{"ts":1798226100.0,"level":"info","event":"call_started","call_uuid":"other","agent":"support"}\n'
    '{"ts":1798226100.5,"level":"info","event":"tool","call_id":"other","turn_id":1,"name":"end_call","ok":null}\n'
    f'{{"ts":1798226170.722,"level":"info","event":"call_started","call_uuid":"{UUID}","agent":"support"}}\n'
    f'{{"ts":1798226172.341,"level":"info","event":"turn","call_id":"{UUID}","turn_id":1,"outcome":"completed","fixed":true}}\n'
    f'{{"ts":1798226176.12,"level":"info","event":"turn_committed","call_id":"{UUID}","turn_id":2}}\n'
    '{"ts":1798226176.599,"level":"info","event":"llm_stats","model":"llama3.1:8b","prompt_eval_count":445,"load_ms":1}\n'
    f'{{"ts":1798226176.6,"level":"info","event":"tool","call_id":"{UUID}","turn_id":2,"name":"transfer_to_person","ok":null}}\n'
    f'{{"ts":1798226176.6,"level":"info","event":"tool","call_id":"{UUID}","turn_id":2,"name":"transfer_to_person","ok":true}}\n'
    f'{{"ts":1798226179.182,"level":"info","event":"turn","call_id":"{UUID}","turn_id":2,"outcome":"completed","fixed":false,"stt_final_ms":660,"turn_committed_ms":660,"llm_first_token_ms":1140,"tts_first_audio_ms":1526,"audio_sent_ms":1526,"audio_heard_ms":1540}}\n'
    f'{{"ts":1798226179.202,"level":"info","event":"call_end","call_id":"{UUID}","reason":"transferred","turns":2}}\n'
)


async def test_text_runner_with_rule_llm_passes_every_seed_case() -> None:
    runner = TextRunner(RuleLlm(), agent)
    failed = []
    for case in load_cases(ROOT / "evals" / "support.toml"):
        scores = run_checks(case, await runner.run(case))
        assert scores, case.id
        failed += [f"{case.id}:{s.name}" for s in scores if s.value != 1.0]
    assert failed == []


class WrongLlm:
    async def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]:
        yield TokenDelta("We are open all day on Sunday.")


async def test_text_runner_fails_a_deliberately_wrong_reply() -> None:
    case = next(c for c in load_cases(ROOT / "evals" / "support.toml") if c.id == "sunday_closed")
    scores = run_checks(case, await TextRunner(WrongLlm(), agent).run(case))
    assert any(s.value == 0.0 for s in scores)


async def test_text_runner_records_tool_end_and_stops_after_the_call_ends() -> None:
    case = next(c for c in load_cases(ROOT / "evals" / "support.toml") if c.id == "goodbye")
    obs = await TextRunner(RuleLlm(), agent).run(case)
    assert obs.tools == ("end_call",) and obs.end == "hangup" and obs.call_uuid is None


def test_sip_runner_parses_the_worker_log() -> None:
    obs = SipRunner.parse(LOG, window=(1798226170.0, 1798226180.0))
    assert obs.call_uuid == UUID
    assert obs.tools == ("transfer_to_person",)  # the ok:true line is the same call finishing
    assert obs.end == "transfer"
    assert obs.replies == ()
    assert obs.timings_ms == {
        "stt_final_ms": 660,
        "llm_first_token_ms": 1140,
        "tts_first_audio_ms": 1526,
        "audio_heard_ms": 1540,
    }


def test_sip_runner_filters_by_uuid_and_ignores_other_calls() -> None:
    obs = SipRunner.parse(LOG, call_uuid="other")
    assert obs.tools == ("end_call",) and obs.end is None
