import asyncio

import httpx

from clixon_ui.client import ClixonClient
from clixon_ui.progress import ProgressHub, parse_progress

NS = "http://clicon.org/controller"


def event(tid, state, devices=()):
    devs = "".join(f"<device><name>{n}</name><conn-state>{c}</conn-state>" + (f"<result>{r}</result>" if r else "") + "</device>"
                   for n, c, r in devices)
    return (f'<notification xmlns="urn:ietf:params:xml:ns:netconf:notification:1.0"><eventTime>2026-12-17T10:00:00Z</eventTime>'
            f'<controller-transaction-progress xmlns="{NS}"><tid>{tid}</tid><state>{state}</state>{devs}'
            f'</controller-transaction-progress></notification>')


def test_parse():
    p = parse_progress(event(5, "ACTIONS", [("a", "OPEN", "SUCCESS"), ("b", "CONNECTING", None)]))
    assert (p.tid, p.state, p.terminal, p.finished) == (5, "ACTIONS", False, 1)
    assert p.devices["b"].conn_state == "CONNECTING" and p.devices["b"].result is None
    assert parse_progress(event(5, "DONE")).terminal


def test_parse_ignores_other_events():
    assert parse_progress("<notification><controller-transaction><tid>1</tid></controller-transaction></notification>") is None
    assert parse_progress("not xml") is None


def source_of(*lines, then_hang=True):
    async def source():
        yield None
        for line in lines:
            yield line
        if then_hang:
            await asyncio.sleep(3600)
    return source


async def test_hub_fans_out_and_keeps_latest():
    hub = ProgressHub(source_of(": comment", "data: " + event(1, "INIT"), "", "data: " + event(1, "DONE"), ""))
    a, b = hub.subscribe(), hub.subscribe()
    got = await a.get(2), await a.get(2)
    assert [p.state for p in got] == ["INIT", "DONE"]
    assert [p.state for p in b.drain()] == ["INIT", "DONE"]
    assert hub.connected and hub.latest[1].state == "DONE"
    a.close()
    assert hub._task is not None  # b still listens
    b.close()
    assert hub._task is None and not hub.connected


async def test_hub_unavailable_stays_disconnected():
    async def source():
        raise RuntimeError("HTTP 406")
        yield
    hub = ProgressHub(source)
    sub = hub.subscribe()
    await asyncio.sleep(0.05)
    assert not hub.connected and hub.error == "HTTP 406"
    sub.close()


def client_with(hub, handler):
    c = ClixonClient("https://x:1443", transport=httpx.MockTransport(handler))
    c.progress = hub
    return c


def tx(state):
    return httpx.Response(200, json={"clixon-controller:transaction": [{"tid": 9, "state": state, "result": "SUCCESS"}]})


async def test_wait_transaction_reads_once_per_event_not_per_interval():
    reads = []
    stream_up = asyncio.Event()

    async def source():
        yield None
        await stream_up.wait()
        yield "data: " + event(9, "ACTIONS", [("a", "CONNECTING", None)])
        yield ""
        await asyncio.sleep(0.2)
        yield "data: " + event(9, "DONE", [("a", "OPEN", "SUCCESS")])
        yield ""
        await asyncio.sleep(3600)

    def handler(r):
        reads.append(r.url.path)
        return tx("DONE" if len(reads) > 1 else "ACTIONS")

    hub = ProgressHub(source)
    page = hub.subscribe()  # an open page keeps the stream up
    await asyncio.sleep(0.05)
    assert hub.connected
    c = client_with(hub, handler)
    seen = []
    first = c.wait_transaction(9, interval=0.01, on_progress=seen.append)
    task = asyncio.ensure_future(first)
    await asyncio.sleep(0.1)  # a 0.01 s poll would have read ~10 times by now
    assert len(reads) == 1
    stream_up.set()
    tr = await asyncio.wait_for(task, 3)
    assert tr["state"] == "DONE" and len(reads) == 2
    assert [p.state for p in seen] == ["ACTIONS", "DONE"]
    assert hub._task is not None  # the call closed its own subscription, the page's stays
    page.close()
    assert hub._task is None


async def test_wait_transaction_polls_when_no_stream():
    reads = []

    async def source():
        raise RuntimeError("HTTP 404")
        yield

    def handler(r):
        reads.append(1)
        return tx("DONE" if len(reads) > 2 else "ACTIONS")

    c = client_with(ProgressHub(source), handler)
    tr = await asyncio.wait_for(c.wait_transaction(9, interval=0.01), 3)
    assert tr["state"] == "DONE" and len(reads) == 3
