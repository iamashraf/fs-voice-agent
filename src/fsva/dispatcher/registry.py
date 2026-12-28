"""Who is healthy and who has room. Pure state on an injected clock; no I/O."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from fsva.clock import Clock

HEARTBEAT_TIMEOUT_S = 6.0
MAX_WORKER_CAPACITY = (
    256  # a register claiming more is refused: one shared key must not let a worker claim every call
)
RESERVATION_TTL_S = 5.0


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
    epoch: int = 1  # counts the registers of this id; a takeover makes it grow


@dataclass(frozen=True)
class Reservation:
    call_uuid: str
    worker_id: str
    agent: str
    token: str
    expires_at: float
    sock: int = 0  # id(ws) of the control socket the reserve went out on; 0 when unknown. Python may reuse an id after the socket is freed, so this binds a reply to a live socket, not for ever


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

    def register(  # noqa: PLR0913  one register message, one parameter per field
        self,
        worker_id: str,
        address: str,
        agents: Iterable[str],
        capacity: int,
        calls: set[str],
        reserved: Iterable[str] = (),
        sock: int = 0,
    ) -> WorkerInfo:
        old = self.workers.get(worker_id)
        w = WorkerInfo(worker_id, address, frozenset(agents), capacity, set(calls), self._clock.now())
        w.epoch = old.epoch + 1 if old is not None else 1
        # A reservation survives only if the worker says it still holds it. It moves to the new socket;
        # the rest are freed now (a restarted worker holds none), not after the 5 s expiry.
        live = set(reserved) | set(calls)
        for uuid, r in list(self.reservations.items()):
            if r.worker_id != worker_id:
                continue
            if uuid in live:
                self.reservations[uuid] = replace(r, sock=sock)
            else:
                del self.reservations[uuid]
        # No drain is inherited: the worker re-sends "draining" right after it registers (control.py).
        self.workers[worker_id] = w
        return w

    def heartbeat(self, worker_id: str, calls: set[str]) -> None:
        w = self.workers.get(worker_id)
        if w is None:
            return
        w.last_seen = self._clock.now()
        w.calls = set(calls)
        for uuid in calls:  # the call connected: it now counts as a call, not a reservation
            held = self.reservations.get(uuid)
            if held is not None and held.worker_id == worker_id:  # a worker cannot clear another's
                del self.reservations[uuid]

    def disconnected(self, worker_id: str) -> None:
        w = self.workers.get(worker_id)
        if w is not None:
            w.connected = False

    def set_draining(self, worker_id: str) -> None:
        w = self.workers.get(worker_id)
        if w is not None:
            w.draining = True

    def call_ended(self, worker_id: str, call_uuid: str, sock: int = 0) -> None:
        held = self.reservations.get(call_uuid)
        if held is not None and held.worker_id == worker_id and (not held.sock or held.sock == sock):
            del self.reservations[call_uuid]  # only the worker and socket that hold it can end it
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

    def reserve(self, call_uuid: str, worker_id: str, agent: str, token: str, sock: int = 0) -> Reservation:
        r = Reservation(call_uuid, worker_id, agent, token, self._clock.now() + self._ttl, sock)
        self.reservations[call_uuid] = r
        return r
