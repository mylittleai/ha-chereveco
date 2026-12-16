"""Chereveco: Home Assistant as the backup store for chereveco's settings ring.

One config entry per site. The boards reach this store at /ring/v1/ on Home Assistant's own port;
Home Assistant never contacts a board.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import CONF_RING, DOMAIN, MANUFACTURER, SIGNAL_SITE, TICK
from .hub import RingStore, async_get_store

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class SiteData:
    store: RingStore
    ring: str
    entry_id: str
    site_device_id: str = ""  # the site's device, which its boards' devices link to
    known: dict[str, set[str]] = field(default_factory=dict)  # platform -> boards with entities

    @property
    def site(self) -> dict | None:
        return self.store.backend.data["sites"].get(self.ring)


type ChereConfigEntry = ConfigEntry[SiteData]


def board_identifier(ring: str, member: str) -> tuple[str, str]:
    return (DOMAIN, f"{ring}_{member}")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> None | bool:
    store = await async_get_store(hass)
    entries = {entry.data[CONF_RING] for entry in hass.config_entries.async_entries(DOMAIN)}
    for ring in store.backend.data["sites"]:
        if ring not in entries:  # paired while its flow was closed, or before a restart
            store.async_add_entry(ring)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ChereConfigEntry) -> bool:
    store = await async_get_store(hass)
    entry.runtime_data = data = SiteData(store, entry.data[CONF_RING], entry.entry_id)
    signal = SIGNAL_SITE.format(data.ring)
    site = data.site or {}
    data.site_device_id = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, data.ring)}, name=site.get("name", entry.title),
        manufacturer=MANUFACTURER, model="Site", entry_type=dr.DeviceEntryType.SERVICE).id

    @callback
    def changed() -> None:
        site = data.site
        if site is None:
            return
        if site["name"] != entry.title:  # renamed on a board
            hass.config_entries.async_update_entry(entry, title=site["name"])
        registry = dr.async_get(hass)
        if (device := registry.async_get(data.site_device_id)) and device.name != site["name"]:
            registry.async_update_device(device.id, name=site["name"])
        for member, row in site["roster"].items():
            device = registry.async_get_device_by_identifier(board_identifier(data.ring, member), entry.entry_id)
            if device and (device.name, device.model, device.sw_version) != (row["name"] or member, row["dev"],
                                                                                row["build"]):
                registry.async_update_device(device.id, name=row["name"] or member, model=row["dev"],
                                             sw_version=row["build"])

    @callback
    def tick(_now: object) -> None:  # Connected and Last seen age with the clock
        async_dispatcher_send(hass, signal)

    entry.async_on_unload(async_dispatcher_connect(hass, signal, changed))
    entry.async_on_unload(async_track_time_interval(hass, tick, TICK))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ChereConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Deleting the site: its key and settings go, and its hub is told 410 from then on."""
    store = await async_get_store(hass)
    store.backend.forget(entry.data[CONF_RING])
    await store.async_changed()


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ChereConfigEntry,
                                           device: dr.DeviceEntry) -> bool:
    """Removes a board from the site's list. A board still in the site comes back with the hub's
    next report, and keeps its access: this is only the list."""
    data = entry.runtime_data
    for domain, ident in device.identifiers:
        if domain == DOMAIN and ident.startswith(data.ring + "_"):
            member = ident.removeprefix(data.ring + "_")
            data.store.backend.remove_row(data.ring, member)
            for known in data.known.values():
                known.discard(member)
            await data.store.async_changed()
            return True
    return False  # the site's own device goes with the site
