"""Dispatcher placement and health rules (spec section 8), on a fake clock."""

from fsva.clock import FakeClock
from fsva.dispatcher.registry import Registry


def _reg() -> tuple[FakeClock, Registry]:
    clock = FakeClock()
    reg = Registry(clock)
    reg.register("w1", "ws://w1/earshot", {"support"}, capacity=4, calls=set())
    reg.register("w2", "ws://w2/earshot", {"support", "sales"}, capacity=2, calls=set())
    return clock, reg


def test_most_free_capacity_that_serves_the_agent() -> None:
    _, reg = _reg()
    assert [w.worker_id for w in reg.candidates("support", set())] == ["w1", "w2"]
    assert [w.worker_id for w in reg.candidates("sales", set())] == ["w2"]
    assert reg.candidates("billing", set()) == []


def test_reservations_count_against_capacity_and_expire_after_5s() -> None:
    clock, reg = _reg()
    for i in range(3):
        reg.reserve(f"call-{i}", "w1", "support", "t")
    assert [w.worker_id for w in reg.candidates("support", set())] == ["w2", "w1"]
    clock._now = 5.1
    reg.expire()
    assert reg.free("w1") == 4


def test_connected_call_reported_in_heartbeat_replaces_reservation() -> None:
    clock, reg = _reg()
    reg.reserve("call-1", "w2", "support", "t")
    reg.heartbeat("w2", {"call-1"})
    clock._now = 10.0
    reg.heartbeat("w2", {"call-1"})
    reg.expire()
    assert reg.free("w2") == 1


def test_no_heartbeat_for_6s_or_closed_socket_is_unhealthy() -> None:
    clock, reg = _reg()
    clock._now = 5.0
    reg.heartbeat("w2", set())
    clock._now = 6.5
    assert [w.worker_id for w in reg.candidates("support", set())] == ["w2"]
    reg.disconnected("w2")
    assert reg.candidates("support", set()) == []


def test_draining_and_excluded_workers_get_no_calls() -> None:
    _, reg = _reg()
    reg.set_draining("w1")
    assert [w.worker_id for w in reg.candidates("support", set())] == ["w2"]
    assert reg.candidates("support", {"w2"}) == []


def test_reregister_after_dispatcher_restart_reports_running_calls() -> None:
    clock = FakeClock()
    reg = Registry(clock)
    reg.register("w1", "ws://w1/earshot", {"support"}, capacity=2, calls={"a", "b"})
    assert reg.candidates("support", set()) == []
