"""Timers for pages that refresh themselves: they pause while the browser tab is hidden.

NiceGUI timers run on the server, so a forgotten background tab would keep asking the controller. The browser tells
us when the tab is hidden or shown again (`visibilitychange`); hidden tabs skip their ticks and refresh once on return."""

from __future__ import annotations

import time

from nicegui import background_tasks, ui

_hidden: set = set()  # clients (browser tabs) that are currently hidden
_wake: dict = {}  # client -> [(timer, refresh)] to run once when the tab is shown again

_JS = "<script>document.addEventListener('visibilitychange',()=>emitEvent('tab_visibility',{hidden:document.hidden}))</script>"


def install() -> None:
    """Once per browser tab (the shell page calls it)."""
    page = ui.context.client
    ui.add_body_html(_JS)
    ui.on("tab_visibility", lambda e: _changed(page, bool(e.args.get("hidden"))))
    page.on_delete(lambda: (_hidden.discard(page), _wake.pop(page, None)))


def hidden(page=None) -> bool:
    return (page or ui.context.client) in _hidden


def poll(interval: float, refresh, wake=None) -> ui.timer:
    """`ui.timer(interval, refresh)` that does nothing while the tab is hidden. `refresh` is an async function;
    `wake` (default `refresh`) is what runs once when the tab is shown again."""
    page = ui.context.client

    async def tick() -> None:
        if page not in _hidden:
            await refresh()

    timer = ui.timer(interval, tick)
    _wake.setdefault(page, []).append((timer, wake or refresh))
    return timer


def _changed(page, is_hidden: bool) -> None:
    if is_hidden:
        _hidden.add(page)
        return
    _hidden.discard(page)
    alive = [(t, r) for t, r in _wake.get(page, []) if not t.is_deleted]  # timers of pages the user left are gone
    _wake[page] = alive
    for _, refresh in alive:
        background_tasks.create(refresh(), name="refresh after tab became visible")


def follow(client, refresh, on_event=None, *, busy=None, fallback: float = 5.0, safety: float = 60.0, settle: float = 20.0) -> None:
    """Keep a page current from the controller's progress stream instead of polling it every few seconds.

    `on_event(progress)` runs for each event (patch what is on screen, no controller call; return True to ask for a reload). When an event says a
    transaction ended, the cached reads are dropped and `refresh()` runs once. Without a stream (demo, not served,
    controller down) it polls every `fallback` s. With the stream up a refresh still runs every `safety` s, because
    changes made outside a transaction (a device dropping its session) send no event.
    Call it from the page builder: the timers are deleted with the page."""
    hub = client.progress
    if hub is None:
        poll(fallback, refresh)
        return
    sub = hub.subscribe()
    state = {"last": time.monotonic(), "settle_until": 0.0}

    async def run() -> None:
        state["last"] = time.monotonic()
        await refresh()

    async def drain() -> None:
        events = sub.drain()
        if not events:
            return
        wanted = False
        if on_event:
            for p in events:
                wanted = bool(on_event(p)) or wanted  # True = "this needs a reload" (something the page does not know yet)
        if any(p.terminal for p in events):
            state["settle_until"] = time.monotonic() + settle
        if (wanted or any(p.terminal for p in events)) and not hidden():  # a hidden tab refreshes when it is shown again
            client.invalidate()
            await run()

    async def periodic() -> None:
        now = time.monotonic()
        fast = not hub.connected or now < state["settle_until"] or bool(busy and busy())
        if now - state["last"] >= (fallback if fast else safety):
            client.invalidate()
            await run()

    ui.timer(0.3, drain)
    poll(1.0, periodic, wake=run)
