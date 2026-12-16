"""The boards' views: what reaches the backend and what doesn't, and the shared vectors."""

from __future__ import annotations

import json
import pathlib

from homeassistant.core import HomeAssistant

from custom_components.chereveco.ring import vectors
from custom_components.chereveco.ring.store_wire import BODY_MAX

from .conftest import Hub, back_up


async def test_the_copy_reproduces_chereveco_s_store_vectors() -> None:
    """chereveco's bin/test-host checks the fixture is identical to its own."""
    fixture = json.loads((pathlib.Path(__file__).parent / "fixtures" / "store-vectors.json").read_text())
    assert vectors.make() == fixture


async def test_a_body_over_the_cap_is_refused_unread(hass: HomeAssistant, setup) -> None:
    r = await setup.post("/ring/v1/store", data=b"x" * (BODY_MAX + 1))
    assert r.status == 413


async def test_unknown_paths_and_methods(hass: HomeAssistant, setup) -> None:
    assert (await setup.post("/ring/v1/nothing", data=b"{}")).status == 404
    assert (await setup.get("/ring/v1/store")).status == 405


async def test_garbage_is_refused(hass: HomeAssistant, setup) -> None:
    assert (await setup.post("/ring/v1/pair/commit", data=b"not json")).status == 400
    assert (await setup.post("/ring/v1/store", data=b"\x00" * 40)).status == 400


async def test_an_upload_for_an_unknown_ring_is_refused(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    assert await hass.async_add_executor_job(hub.upload) == "failed"  # never backed up here


async def test_an_upload_with_the_wrong_key_is_refused(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    hub.ring_key = bytes(32)
    assert await hass.async_add_executor_job(hub.upload) == "failed"


async def test_the_sites_list_shows_no_site_without_a_window(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    r = await setup.post("/ring/v1/sites", data=b'{"v":2}')
    assert (r.status, await r.json()) == (200, {"v": 2, "sites": []})


async def test_too_many_pairings_from_one_address(hass: HomeAssistant, setup) -> None:
    statuses = [(await setup.post("/ring/v1/sites", data=b'{"v":2}')).status for _ in range(11)]
    assert statuses[:10] == [200] * 10 and statuses[10] == 429
