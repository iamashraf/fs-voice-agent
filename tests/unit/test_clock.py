import asyncio

from fsva.clock import FakeClock


async def test_sleepers_wake_in_deadline_order_only_on_advance() -> None:
    clock = FakeClock()
    woke: list[str] = []

    async def nap(name: str, s: float) -> None:
        await clock.sleep(s)
        woke.append(f"{name}@{clock.now():.2f}")

    tasks = [asyncio.create_task(nap("b", 0.2)), asyncio.create_task(nap("a", 0.1))]
    await clock.advance(0.05)
    assert woke == []
    await clock.advance(0.5)
    assert woke == ["a@0.10", "b@0.20"]
    assert clock.now() == 0.55
    await asyncio.gather(*tasks)


async def test_chained_sleeps_run_inside_one_advance() -> None:
    clock = FakeClock()
    ticks: list[float] = []

    async def ticker() -> None:
        for _ in range(5):
            await clock.sleep(0.02)
            ticks.append(round(clock.now(), 2))

    t = asyncio.create_task(ticker())
    await clock.advance(0.1)
    assert ticks == [0.02, 0.04, 0.06, 0.08, 0.1]
    await t
