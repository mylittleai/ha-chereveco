"""The site's and its boards' entities: all read the store's copy, as the site's hub reported it."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ChereConfigEntry, SiteData, board_identifier
from .const import DOMAIN, MANUFACTURER, SIGNAL_SITE


class SiteEntity(Entity):
    """An entity of the site's device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, data: SiteData, key: str) -> None:
        self.data = data
        self._attr_translation_key = key
        self._attr_unique_id = f"{data.ring}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, data.ring)})  # made at the entry's setup

    @property
    def available(self) -> bool:
        return self.data.site is not None

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_SITE.format(self.data.ring),
                                                      self.async_write_ha_state))


class BoardEntity(SiteEntity):
    """An entity of one board's device, linked to its site."""

    def __init__(self, data: SiteData, member: str, key: str) -> None:
        super().__init__(data, key)
        self.member = member
        self._attr_unique_id = f"{data.ring}_{member}_{key}"
        row = self.row or {}
        self._attr_device_info = DeviceInfo(identifiers={board_identifier(data.ring, member)},
                                            name=row.get("name") or member, manufacturer=MANUFACTURER,
                                            model=row.get("dev"), sw_version=row.get("build"),
                                            via_device_id=data.site_device_id)

    @property
    def row(self) -> dict[str, Any] | None:
        site = self.data.site
        return site["roster"].get(self.member) if site else None

    @property
    def available(self) -> bool:
        return self.row is not None


def add_boards(entry: ChereConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback, platform: str,
               make: Callable[[SiteData, str], Iterable[BoardEntity]]) -> None:
    """Adds entities for each board the hub reports, now and whenever a new one appears."""
    data = entry.runtime_data
    known = data.known.setdefault(platform, set())

    @callback
    def add_new() -> None:
        site = data.site
        new = [member for member in (site["roster"] if site else {}) if member not in known]
        known.update(new)
        async_add_entities([entity for member in new for entity in make(data, member)])

    add_new()
    entry.async_on_unload(async_dispatcher_connect(entry.runtime_data.store.hass, SIGNAL_SITE.format(data.ring),
                                                   add_new))
