"""Fixtures: a site's hub board, played by the reference's board side (ring/board.py) in a thread,
posting to the integration's views over HTTP as a board does."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Callable

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.setup import async_setup_component

from custom_components.chereveco.const import DOMAIN
from custom_components.chereveco.ring import board
from custom_components.chereveco.ring.core import Node

PT = 1_800_000_000_000


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def hub_node(member: str | None = None, site: str = "Example") -> Node:
    member = member or secrets.token_hex(8)
    node = Node({"member": member, "profile": "0a1b2c3d", "device": "c6-amoled-216", "epoch": secrets.token_hex(8),
                 "seq": 0, "clock": [0, 0], "hub": {"no": 1, "m": member, "a": "board-a:7741", "t": [PT, 0, member]},
                 "cur": {"epoch": "", "seq": 0}, "push_all": False, "push_from": 0, "entries": []})
    node.edit("p", "site", "name", site, False, PT)
    node.edit("p", "ha", "token", "s3cr3t-token", True, PT)
    node.edit("b", "shell", "name", "Board A", False, PT)  # board scope: never leaves the board
    return node


class Hub:
    """A site's hub board: its ring, its roster and its uploads, over HTTP from a worker thread."""

    def __init__(self, hass: HomeAssistant, client, site: str = "Example") -> None:
        self.hass, self.client = hass, client
        self.node = hub_node(site=site)
        self.ring_id, self.ring_key = secrets.token_bytes(8), secrets.token_bytes(32)
        self.ring = self.ring_id.hex()
        self.site = site
        self.uploader = board.Uploader()
        self.roster = board.Roster()
        self.roster.note(self.node.member, "c6-amoled-216", "Board A", "v1.0-140-g75f4146", "192.0.2.10")
        self.code: str | None = None
        self.code_shown = asyncio.Event()

    def _post(self, path: str, data: bytes) -> tuple[int, bytes]:
        async def go():
            r = await self.client.post(path, data=data)
            return r.status, await r.read()
        return asyncio.run_coroutine_threadsafe(go(), self.hass.loop).result(10)

    def post_json(self, path, obj):
        status, body = self._post(path, json.dumps(obj).encode())
        return status, json.loads(body) if body else {}

    def show(self, code: str) -> None:
        self.code = code
        self.hass.loop.call_soon_threadsafe(self.code_shown.set)

    def invitation(self) -> dict:
        return {"v": 1, "ring": self.ring, "key": self.ring_key.hex(), "hub": self.node.hub,
                "prof": self.node.profile, "from": self.node.member, "site": self.site}

    def back_up(self, allowed: Callable[[], bool] = lambda: True):
        """The hub's Back up to Home Assistant: shows the code, Allow, then waits for the store."""
        return board.back_up_to(self.post_json, self.show, allowed, self.invitation(), wait=lambda: time.sleep(0.01))

    def upload(self, stop: bool = False) -> str:
        return self.uploader.run(self.node, self.ring_id, self.ring_key, self._post, self.roster, stop)


async def until(condition: Callable[[], bool], timeout: float = 5) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def flow_step(hass: HomeAssistant, flow_id: str, manager=None) -> str | None:
    """The step a flow is on, or None once it has finished. `manager`: the options flows'."""
    try:
        return (manager or hass.config_entries.flow).async_get(flow_id)["step_id"]
    except UnknownFlow:
        return None


async def type_code(hass: HomeAssistant, flow_id: str, code: str, manager=None):
    """Types the board's code and, if the flow then waits for the board's Allow, follows it to
    its end: the flow's last result."""
    manager = manager or hass.config_entries.flow
    result = await manager.async_configure(flow_id, {"code": code})
    if result["type"] is FlowResultType.SHOW_PROGRESS:
        await until(lambda: flow_step(hass, flow_id, manager) != "wait_allow")
        result = await manager.async_configure(flow_id)
    return result


@pytest.fixture
async def setup(hass: HomeAssistant, hass_client_no_auth):
    """The integration set up (so its views are registered), then a client for the boards."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    return await hass_client_no_auth()


async def start_backup(hass: HomeAssistant, hub: Hub, allowed: Callable[[], bool] = lambda: True):
    """The owner starts Back up a site in HA and enters HA's address on the hub; returns once the
    board shows its code and HA asks for it: (flow id, the board's job)."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    flow_id = result["flow_id"]
    hub.code_shown.clear()
    job = hass.async_add_executor_job(hub.back_up, allowed)
    await hub.code_shown.wait()
    await until(lambda: flow_step(hass, flow_id) == "code")
    return flow_id, job


async def back_up(hass: HomeAssistant, hub: Hub):
    """The owner backs the hub's site up: HA's flow and the board together. Returns the flow's
    last result and the board's answer."""
    flow_id, job = await start_backup(hass, hub)
    result = await type_code(hass, flow_id, hub.code)
    answer = await job
    await hass.async_block_till_done()
    return result, answer
