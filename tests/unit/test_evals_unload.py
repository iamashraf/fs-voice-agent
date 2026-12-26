"""--unload-agent frees the agent model between phase 1 and the judge, so a shared server never holds both."""

from __future__ import annotations

from aiohttp import web

from fsva.evals.__main__ import unload_model


async def test_unload_model_posts_keep_alive_zero() -> None:
    seen: list[dict[str, object]] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append(await request.json())
        return web.json_response({"done": True})

    app = web.Application()
    app.router.add_post("/api/generate", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    try:
        await unload_model(f"http://127.0.0.1:{port}", "llama3.1:8b")
    finally:
        await runner.cleanup()
    assert seen == [{"model": "llama3.1:8b", "keep_alive": 0}]
