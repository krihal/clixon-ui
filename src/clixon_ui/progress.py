"""Live transaction progress from the controller's `controller-transaction-progress` stream.

Clixon's native RESTCONF serves notification streams as SSE (RFC 8040 section 6) at `<url>/streams/<name>`, XML only,
no replay. The controller sends one notification whenever a transaction changes state or a device in it changes
connection state: `tid`, `state` (INIT, ACTIONS, RESOLVED, DONE) and per device its `conn-state` and, once the device
has left the transaction, its `result`. It is a snapshot that can lag: the final answer is still the transaction itself.

`ProgressHub` keeps ONE stream open for the whole UI while anyone listens, and fans events out. If the stream cannot
be opened, `connected` stays False and callers fall back to polling. Pure parts (`parse_progress`) are unit tested."""

from __future__ import annotations

import asyncio
import sys
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

STREAM = "controller-transaction-progress"
TERMINAL = frozenset({"RESOLVED", "DONE"})  # the transaction is over (RESOLVED = failed, being rolled back)
STALE_AFTER = 60.0  # a subscriber that has not looked at its queue for this long is forgotten (page left)
BACKLOG = 64  # newest transactions remembered, so a caller that subscribes late can still see how its tid went


@dataclass(frozen=True)
class DeviceProgress:
    conn_state: str
    result: str | None = None  # set once the device has left the transaction


@dataclass(frozen=True)
class Progress:
    tid: int
    state: str
    devices: dict[str, DeviceProgress] = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL

    @property
    def finished(self) -> int:
        """Devices that already left the transaction."""
        return sum(d.result is not None for d in self.devices.values())


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_progress(text: str) -> Progress | None:
    """One SSE event body (`<notification>...<controller-transaction-progress>...`) -> Progress, None if it is
    something else or unreadable."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    node = root if _local(root.tag) == STREAM else next((e for e in root.iter() if _local(e.tag) == STREAM), None)
    if node is None:
        return None
    fields = {_local(e.tag): (e.text or "").strip() for e in node if _local(e.tag) != "device"}
    try:
        tid = int(fields["tid"])
    except (KeyError, ValueError):
        return None
    devices: dict[str, DeviceProgress] = {}
    for dev in (e for e in node if _local(e.tag) == "device"):
        f = {_local(e.tag): (e.text or "").strip() for e in dev}
        if f.get("name"):
            devices[f["name"]] = DeviceProgress(f.get("conn-state", ""), f.get("result") or None)
    return Progress(tid, fields.get("state", ""), devices)


def _log(msg: str) -> None:
    print(f"progress: {msg}", file=sys.stderr, flush=True)


class Subscription:
    """A listener's queue. Poll it with `drain()` (page timers) or wait with `get()` (a running call)."""

    def __init__(self, hub: ProgressHub):
        self._hub = hub
        self._queue: asyncio.Queue[Progress | None] = asyncio.Queue(maxsize=500)
        self.touched = time.monotonic()

    def push(self, p: Progress) -> None:
        if self._queue.full():  # a listener that does not keep up loses its oldest events, never blocks the stream
            self._queue.get_nowait()
        self._queue.put_nowait(p)

    def drain(self) -> list[Progress]:
        self.touched = time.monotonic()
        out = []
        while not self._queue.empty():
            if (p := self._queue.get_nowait()) is not None:
                out.append(p)
        return out

    async def get(self, timeout: float) -> Progress | None:
        """Next event, None on timeout or when closed."""
        self.touched = time.monotonic()
        try:
            return await asyncio.wait_for(self._queue.get(), timeout)
        except TimeoutError:
            return None

    def close(self) -> None:
        self._hub._unsubscribe(self)
        if not self._queue.full():
            self._queue.put_nowait(None)  # wake a waiting get()


class ProgressHub:
    """`source()` is an async generator: raises when the stream cannot be opened, yields None once it is open and then
    every SSE line (without line break)."""

    def __init__(self, source: Callable[[], AsyncIterator[str | None]]):
        self._source = source
        self._subs: set[Subscription] = set()
        self._task: asyncio.Task | None = None
        self.connected = False
        self.error: str | None = None  # why the last attempt failed
        self.latest: OrderedDict[int, Progress] = OrderedDict()

    def subscribe(self) -> Subscription:
        self._prune()
        sub = Subscription(self)
        self._subs.add(sub)
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())
        return sub

    def _unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)
        if not self._subs:
            self.stop()

    def _prune(self) -> None:
        now = time.monotonic()
        for s in [s for s in self._subs if now - s.touched > STALE_AFTER]:
            self._subs.discard(s)
        if not self._subs:
            self.stop()

    def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        self.connected = False

    async def _run(self) -> None:
        delay = 2.0
        while True:
            data: list[str] = []
            try:
                async for line in self._source():
                    if line is None:
                        self.connected, self.error, delay = True, None, 2.0
                        _log("stream open")
                    elif line.startswith("data:"):
                        data.append(line[5:].removeprefix(" "))
                    elif line == "" and data:
                        self._dispatch("\n".join(data))
                        data = []
                self.error = "the controller closed the stream"
            except asyncio.CancelledError:
                raise
            except Exception as e:  # refused, 404/406 (streams not served), timeout: keep trying, slowly
                self.error = str(e) or type(e).__name__
            self.connected = False
            _log(f"stream down: {self.error}; retry in {delay:.0f}s")
            self._prune()
            if not self._subs:
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    def _dispatch(self, text: str) -> None:
        p = parse_progress(text)
        if p is None:
            return
        self.latest[p.tid] = p
        self.latest.move_to_end(p.tid)
        while len(self.latest) > BACKLOG:
            self.latest.popitem(last=False)
        self._prune()
        for s in self._subs:
            s.push(p)
