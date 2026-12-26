"""OllamaLlm logs the counters Ollama returns with each reply, so a cache miss shows up in the worker log."""

import json
import logging

import pytest
from aiohttp import web

from fsva.providers.base import TokenDelta
from fsva.providers.local import OllamaLlm


async def _serve(lines: list[dict[str, object]]) -> tuple[web.AppRunner, str]:
    async def chat(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse()
        await resp.prepare(request)
        for line in lines:
            await resp.write(json.dumps(line).encode() + b"\n")
        return resp

    app = web.Application()
    app.router.add_post("/api/chat", chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


async def test_final_chunk_counters_are_logged_in_ms(caplog: pytest.LogCaptureFixture) -> None:
    runner, url = await _serve(
        [
            {"message": {"content": "Hi"}, "done": False},
            {
                "message": {"content": ""},
                "done": True,
                "prompt_eval_count": 812,
                "prompt_eval_duration": 420_000_000,
                "eval_count": 9,
                "eval_duration": 300_000_000,
                "load_duration": 5_000_000,
            },
        ]
    )
    try:
        with caplog.at_level(logging.INFO, logger="fsva.llm"):
            events = [e async for e in OllamaLlm("m", url).reply([{"role": "user", "content": "x"}], [])]
    finally:
        await runner.cleanup()
    assert events == [TokenDelta("Hi")]
    stats = [r.__dict__["fsva_fields"] for r in caplog.records if r.__dict__.get("fsva_event") == "llm_stats"]
    assert stats == [
        {
            "model": "m",
            "prompt_eval_count": 812,
            "prompt_eval_ms": 420,
            "eval_count": 9,
            "eval_ms": 300,
            "load_ms": 5,
        }
    ]
