"""Who is healthy and who has room. Pure state on an injected clock; no I/O."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from fsva.clock import Clock

HEARTBEAT_TIMEOUT_S = 6.0
RESERVATION_TTL_S = 5.0
MAX_WORKER_CAPACITY = (
    256  # a register claiming more is refused: one shared key must not let a worker claim every call
)


@dataclass
class WorkerInfo:
    worker_id: str
    address: str
    agents: frozenset[str]
    capacity: int
    calls: set[str] = field(default_factory=set)
    last_seen: float = 0.0
    connected: bool = True
    draining: bool = False


@dataclass(frozen=True)
class Reservation:
    call_uuid: str
    worker_id: str
    agent: str
    token: str
    expires_at: float


class Registry:
    def __init__(
        self,
        clock: Clock,
        heartbeat_timeout_s: float = HEARTBEAT_TIMEOUT_S,
        reservation_ttl_s: float = RESERVATION_TTL_S,
    ):
        self._clock = clock
        self._hb_timeout = heartbeat_timeout_s
        self._ttl = reservation_ttl_s
        self.workers: dict[str, WorkerInfo] = {}
        self.reservations: dict[str, Reservation] = {}
        self.on_expired: Callable[[int], None] | None = None

    def register(
        self, worker_id: str, address: str, agents: Iterable[str], capacity: int, calls: set[str]
    ) -> WorkerInfo:
        w = WorkerInfo(worker_id, address, frozenset(agents), capacity, set(calls), self._clock.now())
        self.workers[worker_id] = w
        return w

    def heartbeat(self, worker_id: str, calls: set[str]) -> None:
        w = self.workers.get(worker_id)
        if w is None:
            return
        w.last_seen = self._clock.now()
        w.calls = set(calls)
        for uuid in calls:  # the call connected: it now counts as a call, not a reservation
            self.reservations.pop(uuid, None)

    def disconnected(self, worker_id: str) -> None:
        w = self.workers.get(worker_id)
        if w is not None:
            w.connected = False

    def set_draining(self, worker_id: str) -> None:
        w = self.workers.get(worker_id)
        if w is not None:
            w.draining = True

    def call_ended(self, worker_id: str, call_uuid: str) -> None:
        self.reservations.pop(call_uuid, None)
        w = self.workers.get(worker_id)
        if w is not None:
            w.calls.discard(call_uuid)

    def healthy(self, w: WorkerInfo) -> bool:
        return w.connected and self._clock.now() - w.last_seen < self._hb_timeout

    def free(self, worker_id: str) -> int:
        w = self.workers[worker_id]
        held = sum(1 for r in self.reservations.values() if r.worker_id == worker_id)
        return w.capacity - len(w.calls) - held

    def expire(self) -> list[Reservation]:
        now = self._clock.now()
        gone = [r for r in self.reservations.values() if r.expires_at <= now]
        for r in gone:
            del self.reservations[r.call_uuid]
        if gone and self.on_expired is not None:
            self.on_expired(len(gone))
        return gone

    def candidates(self, agent: str, exclude: set[str]) -> list[WorkerInfo]:
        self.expire()
        ok = [
            w
            for w in self.workers.values()
            if w.worker_id not in exclude
            and agent in w.agents
            and not w.draining
            and self.healthy(w)
            and self.free(w.worker_id) > 0
        ]
        return sorted(ok, key=lambda w: (-self.free(w.worker_id), w.worker_id))

    def reserve(self, call_uuid: str, worker_id: str, agent: str, token: str) -> Reservation:
        r = Reservation(call_uuid, worker_id, agent, token, self._clock.now() + self._ttl)
        self.reservations[call_uuid] = r
        return r
