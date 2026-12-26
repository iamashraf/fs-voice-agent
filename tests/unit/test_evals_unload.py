"""--unload-agent frees the agent model between phase 1 and the judge, so a shared server never holds both."""

from __future__ import annotations

from aiohttp import web

from fsva.evals.__main__ import unload_model


async def _serve(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]


async def test_unload_model_posts_keep_alive_zero_then_waits_until_it_leaves_ps() -> None:
    seen: list[dict[str, object]] = []
    ps_calls = 0

    async def generate(request: web.Request) -> web.Response:
        seen.append(await request.json())
        return web.json_response({"done": True})

    async def ps(request: web.Request) -> web.Response:
        nonlocal ps_calls
        ps_calls += 1
        listed = [{"name": "llama3.1:8b"}, {"name": "other"}] if ps_calls < 3 else [{"name": "other"}]
        return web.json_response({"models": listed})

    app = web.Application()
    app.router.add_post("/api/generate", generate)
    app.router.add_get("/api/ps", ps)
    runner, port = await _serve(app)
    try:
        await unload_model(f"http://127.0.0.1:{port}", "llama3.1:8b", poll_s=0.01)
    finally:
        await runner.cleanup()
    assert seen == [{"model": "llama3.1:8b", "keep_alive": 0}]
    assert ps_calls == 3
