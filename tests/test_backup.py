"""Backing up a site (section 10): the flow with a board, the uploads, the site's and boards'
devices, deleting a site (410) and removing a board from the list."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.chereveco import async_remove_config_entry_device
from custom_components.chereveco.const import DOMAIN
from custom_components.chereveco.hub import DATA_STORE, RingStore
from custom_components.chereveco.ring import board

from .conftest import Hub, back_up, flow_step, start_backup, until


def entry_id(hass: HomeAssistant) -> str:
    return hass.config_entries.async_entries(DOMAIN)[0].entry_id


async def test_backing_up_adds_the_site(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    result, joined = await back_up(hass, hub)
    assert result["type"] is FlowResultType.ABORT
    assert (result["reason"], result["description_placeholders"]) == ("backed_up", {"site": "Example"})
    assert joined["name"] == "Home Assistant"
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert (entry.title, entry.unique_id, entry.data) == ("Example", hub.ring, {"ring": hub.ring})


async def test_the_flow_never_shows_the_code(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    flow_id, job = await start_backup(hass, hub)
    shown = str(await hass.config_entries.flow.async_configure(flow_id))
    assert hub.code not in shown
    await hass.config_entries.flow.async_configure(flow_id, {"code": hub.code})
    await until(lambda: flow_step(hass, flow_id) != "wait_allow")
    await hass.config_entries.flow.async_configure(flow_id)
    await job


async def test_three_wrong_codes_end_the_pairing(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    flow_id, job = await start_backup(hass, hub)
    wrong = "000000" if hub.code != "000000" else "111111"
    for _ in range(2):
        result = await hass.config_entries.flow.async_configure(flow_id, {"code": wrong})
        assert result["type"] is FlowResultType.FORM and result["errors"] == {"code": "wrong_code"}
    result = await hass.config_entries.flow.async_configure(flow_id, {"code": wrong})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "pairing_ended"
    with pytest.raises(board.PairFailed, match="said no"):
        await job
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert hass.data[DATA_STORE].backend.data["sites"] == {}


async def test_uploads_make_the_site_and_board_devices(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    hub.roster.note("1a86a214842251fa", "s3-lcd-43", "Board B", "v1.0-140-g75f4146", "192.0.2.11")
    assert await hass.async_add_executor_job(hub.upload) == "complete"
    await hass.async_block_till_done()

    devices = dr.async_get(hass)
    site = devices.async_get_device_by_identifier((DOMAIN, hub.ring), entry_id(hass))
    assert (site.name, site.model, site.entry_type) == ("Example", "Site", dr.DeviceEntryType.SERVICE)
    board_b = devices.async_get_device_by_identifier((DOMAIN, f"{hub.ring}_1a86a214842251fa"), entry_id(hass))
    assert (board_b.name, board_b.model, board_b.sw_version) == ("Board B", "s3-lcd-43", "v1.0-140-g75f4146")
    assert board_b.via_device_id == site.id

    entities = er.async_get(hass)
    connected = entities.async_get_entity_id("binary_sensor", DOMAIN, f"{hub.ring}_1a86a214842251fa_connected")
    assert hass.states.get(connected).state == "on"
    address = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_1a86a214842251fa_address")
    assert entities.async_get(address).disabled_by is er.RegistryEntryDisabler.INTEGRATION

    settings = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_settings")
    assert hass.states.get(settings).state == "2"  # the site name and the token; board scope stays home
    hub_name = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_hub")
    assert hass.states.get(hub_name).state == "Board A"
    last = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_last_backup")
    assert hass.states.get(last).state not in ("unknown", "unavailable")


async def test_last_seen_and_the_address_are_off_until_enabled(hass: HomeAssistant, setup) -> None:
    """Each hub report changes them, so they stay out of history unless the owner wants them."""
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    await hass.async_add_executor_job(hub.upload)
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    for key in ("last_seen", "address"):
        entity_id = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_{hub.node.member}_{key}")
        assert entities.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    connected = entities.async_get_entity_id("binary_sensor", DOMAIN, f"{hub.ring}_{hub.node.member}_connected")
    assert set(hass.states.get(connected).attributes) == {"device_class", "friendly_name"}


async def test_a_board_unseen_for_15_minutes_is_not_connected(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    hub.roster.note("1a86a214842251fa", "s3-lcd-43", "Board B", "v1", "192.0.2.11")
    hub.roster.rows["1a86a214842251fa"]["at"] = time.time() - 16 * 60
    await hass.async_add_executor_job(hub.upload)
    await hass.async_block_till_done()
    connected = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN,
                                                       f"{hub.ring}_1a86a214842251fa_connected")
    assert hass.states.get(connected).state == "off"


async def test_a_rename_on_a_board_renames_the_site(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    await hass.async_add_executor_job(hub.upload)
    hub.node.edit("p", "site", "name", "Casa", False, int(time.time() * 1000))
    await hass.async_add_executor_job(hub.upload)
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN)[0].title == "Casa"
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, hub.ring), entry_id(hass)).name == "Casa"


async def test_the_store_keeps_each_site_in_its_own_file(hass: HomeAssistant, setup, hass_storage) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    await hass.async_add_executor_job(hub.upload)
    meta = hass_storage[DOMAIN]["data"]
    assert meta["sites"] == [hub.ring]
    assert hub.ring_key.hex() not in str(meta)
    site = hass_storage[f"{DOMAIN}.site.{hub.ring}"]["data"]
    assert site["key"] == hub.ring_key.hex()

    again = RingStore(hass)  # Home Assistant restarted
    await again.async_load()
    assert again.backend.data == hass.data[DATA_STORE].backend.data


async def test_backing_up_the_same_site_again_keeps_its_copy(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    await hass.async_add_executor_job(hub.upload)
    result, _ = await back_up(hass, hub)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "backed_up_again"
    assert len(hass.data[DATA_STORE].backend.data["sites"][hub.ring]["entries"]) == 2
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_deleting_the_site_answers_its_hub_410(hass: HomeAssistant, setup, hass_storage) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    await hass.async_add_executor_job(hub.upload)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.site.{hub.ring}" not in hass_storage
    assert hub.ring not in str(hass_storage[DOMAIN]["data"])  # only a digest of the id is kept
    assert await hass.async_add_executor_job(hub.upload) == "gone"


async def test_removing_a_board_from_the_list(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    hub.roster.note("1a86a214842251fa", "s3-lcd-43", "Board B", "v1", "192.0.2.11")
    await hass.async_add_executor_job(hub.upload)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    devices = dr.async_get(hass)
    site = devices.async_get_device_by_identifier((DOMAIN, hub.ring), entry_id(hass))
    assert not await async_remove_config_entry_device(hass, entry, site)  # the site goes with the site
    board_b = devices.async_get_device_by_identifier((DOMAIN, f"{hub.ring}_1a86a214842251fa"), entry_id(hass))
    assert await async_remove_config_entry_device(hass, entry, board_b)
    assert "1a86a214842251fa" not in hass.data[DATA_STORE].backend.data["sites"][hub.ring]["roster"]
    devices.async_remove_device(board_b.id)  # as Home Assistant does after a True
    await hass.async_block_till_done()

    await hass.async_add_executor_job(hub.upload)  # the hub reports it again: it comes back
    await hass.async_block_till_done()
    assert devices.async_get_device_by_identifier((DOMAIN, f"{hub.ring}_1a86a214842251fa"), entry_id(hass)) is not None
    connected = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN,
                                                       f"{hub.ring}_1a86a214842251fa_connected")
    assert hass.states.get(connected).state == "on"


async def test_a_site_paired_without_its_flow_gets_an_entry(hass: HomeAssistant, setup) -> None:
    """The owner typed the code, then closed the flow; the board's Allow came later."""
    hub = Hub(hass, setup)
    allow = threading.Event()
    flow_id, job = await start_backup(hass, hub, lambda: allow.wait(5))
    store = hass.data[DATA_STORE]
    [(sid, _, _)] = store.backend.waiting()
    assert store.backend.type_code(sid, hub.code) == "match"
    hass.config_entries.flow.async_abort(flow_id)
    allow.set()
    await job
    await hass.async_block_till_done()
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert (entry.unique_id, entry.source) == (hub.ring, SOURCE_IMPORT)


async def test_a_site_stored_before_a_restart_without_an_entry_gets_one(hass: HomeAssistant, hass_storage) -> None:
    hass_storage[DOMAIN] = {"version": 1, "minor_version": 1, "key": DOMAIN,
                            "data": {"store": "00112233aabbccdd", "forgotten": [], "sites": ["0102030405060708"]}}
    hass_storage[f"{DOMAIN}.site.0102030405060708"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.site.0102030405060708",
        "data": {"key": "00" * 32, "name": "Office", "profiles": ["0a1b2c3d"], "entries": [], "hub": None,
                 "roster": {}, "epoch": "", "ack": 0, "complete_ms": 0, "stopped": False}}
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert (entry.title, entry.unique_id) == ("Office", "0102030405060708")


class SlowHub(Hub):
    """A hub whose requests reach Home Assistant in two pieces, as a board's do over Wi-Fi."""

    def _post(self, path: str, data: bytes) -> tuple[int, bytes]:
        async def pieces():
            yield data[: len(data) // 2]
            await asyncio.sleep(0.05)
            yield data[len(data) // 2:]

        async def go():
            r = await self.client.post(path, data=pieces())
            return r.status, await r.read()
        return asyncio.run_coroutine_threadsafe(go(), self.hass.loop).result(10)


async def test_an_upload_that_arrives_in_pieces_is_taken_whole(hass: HomeAssistant, setup) -> None:
    hub = SlowHub(hass, setup)
    await back_up(hass, hub)
    assert await hass.async_add_executor_job(hub.upload) == "complete"
