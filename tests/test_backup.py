"""Backing up a site (section 10): the flow with a board, the uploads, the site's and boards'
devices, deleting a site (410) and removing a board from the list."""

from __future__ import annotations

import time

from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.chereveco import async_remove_config_entry_device
from custom_components.chereveco.binary_sensor import Connected
from custom_components.chereveco.const import DOMAIN
from custom_components.chereveco.hub import DATA_STORE, RingStore

from .conftest import Hub, back_up, flow_step, until


def entry_id(hass: HomeAssistant) -> str:
    return hass.config_entries.async_entries(DOMAIN)[0].entry_id


async def test_backing_up_adds_the_site(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    result, joined = await back_up(hass, hub)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example"
    assert result["data"] == {"ring": hub.ring}
    assert joined["name"] == "Home Assistant"
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.unique_id == hub.ring


async def test_the_flow_never_shows_the_code(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    flow_id = result["flow_id"]
    seen = [str(result)]
    seen.append(str(await hass.config_entries.flow.async_configure(flow_id, {})))
    job = hass.async_add_executor_job(hub.back_up)
    await hub.code_shown.wait()
    await until(lambda: flow_step(hass, flow_id) == "code")
    seen.append(str(await hass.config_entries.flow.async_configure(flow_id)))
    assert not any(hub.code in s for s in seen)
    await hass.config_entries.flow.async_configure(flow_id, {"code": hub.code})
    await until(lambda: flow_step(hass, flow_id) != "wait_allow")
    await hass.config_entries.flow.async_configure(flow_id)
    await job


async def test_three_wrong_codes_end_the_pairing(hass: HomeAssistant, setup) -> None:
    hub = Hub(hass, setup)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {})
    job = hass.async_add_executor_job(hub.back_up)
    await hub.code_shown.wait()
    await until(lambda: flow_step(hass, flow_id) == "code")
    wrong = "000000" if hub.code != "000000" else "111111"
    for _ in range(2):
        result = await hass.config_entries.flow.async_configure(flow_id, {"code": wrong})
        assert result["type"] is FlowResultType.FORM and result["errors"] == {"code": "wrong_code"}
    result = await hass.config_entries.flow.async_configure(flow_id, {"code": wrong})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "pairing_ended"
    try:
        await job
        raise AssertionError("the board should have been refused")
    except Exception as e:  # noqa: BLE001
        assert "said no" in str(e)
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
    assert hass.states.get(connected).attributes["reported_by"] == "the site's hub"
    address = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_1a86a214842251fa_address")
    assert entities.async_get(address).disabled_by is er.RegistryEntryDisabler.INTEGRATION

    settings = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_settings")
    assert hass.states.get(settings).state == "2"  # the site name and the token; board scope stays home
    hub_name = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_hub")
    assert hass.states.get(hub_name).state == "Board A"
    last = entities.async_get_entity_id("sensor", DOMAIN, f"{hub.ring}_last_backup")
    assert hass.states.get(last).state not in ("unknown", "unavailable")


async def test_when_a_board_was_last_seen_stays_out_of_history() -> None:
    assert {"last_seen", "reported_by"} <= Connected._unrecorded_attributes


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
    hub.code_shown.clear()
    result, _ = await back_up(hass, hub)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "backed_up_again"
    assert len(hass.data[DATA_STORE].backend.data["sites"][hub.ring]["entries"]) == 2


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
    """The owner closed the flow after typing the code; the board's Allow came later."""
    hub = Hub(hass, setup)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {})
    allow = __import__("threading").Event()
    job = hass.async_add_executor_job(hub.back_up, lambda: allow.wait(5))
    await hub.code_shown.wait()
    await until(lambda: flow_step(hass, flow_id) == "code")
    store = hass.data[DATA_STORE]
    sid = next(iter(store.flows))
    assert store.backend.type_code(sid, hub.code) == "match"  # typed, then the flow was closed
    hass.config_entries.flow.async_abort(flow_id)
    allow.set()
    await job
    await hass.async_block_till_done()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert [e.unique_id for e in entries] == [hub.ring]
    assert entries[0].source == SOURCE_IMPORT
